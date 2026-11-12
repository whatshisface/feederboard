"""Install and inspect a per-user launchd job using this Python environment."""
import argparse
import json
import os
from pathlib import Path
import plistlib
import re
import sqlite3
import subprocess
import sys

from .app import error_message, load_settings, read_flights
from .bundle import BUNDLE_ID, ensure_bundle
from .health import health_report
from .sync import BoardClient


LABEL = 'local.feederboard.flighty'


def python_bundle_identifier():
    """Associate framework Python with its real app, not an invented identity."""
    info = Path(sys.base_prefix) / 'Resources' / 'Python.app' / 'Contents' / 'Info.plist'
    try:
        identifier = plistlib.loads(info.read_bytes()).get('CFBundleIdentifier')
    except (OSError, ValueError, plistlib.InvalidFileException):
        return None
    return identifier if isinstance(identifier, str) and identifier else None


def launchagent(config_path, settings, log_directory, *, launcher=None):
    """Preserve the venv interpreter path: resolving its symlink loses the venv."""
    definition = dict(Label=LABEL,
                ProgramArguments=[os.path.abspath(sys.executable), '-u', '-m', 'feederboard.flighty',
                                  'sync', '--config', str(config_path)],
                WorkingDirectory=str(config_path.parent), RunAtLoad=True,
                StartInterval=settings['interval_seconds'], ProcessType='Background', Umask=0o077,
                StandardOutPath=str(log_directory / 'sync.log'),
                StandardErrorPath=str(log_directory / 'error.log'))
    identifier = python_bundle_identifier()
    if launcher:
        definition['ProgramArguments'].insert(0, str(launcher))
        definition['AssociatedBundleIdentifiers'] = [BUNDLE_ID]
    elif identifier:
        definition['AssociatedBundleIdentifiers'] = [identifier]
    return definition


def launchctl(*args, check=True):
    result = subprocess.run(['/bin/launchctl', *args], capture_output=True, text=True)
    if check and result.returncode:
        raise RuntimeError(f'launchctl {args[0]} failed: {result.stderr.strip()}')
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description='Manage the Flighty macOS login agent.')
    parser.add_argument('command', choices=('install', 'repair', 'status', 'run-now', 'uninstall'))
    parser.add_argument('--config', default='flighty.yaml')
    args = parser.parse_args(argv)
    if sys.platform != 'darwin':
        parser.error('LaunchAgents require macOS')
    config = Path(args.config).expanduser().resolve()
    domain = f'gui/{os.getuid()}'
    target = domain + '/' + LABEL
    plist = Path.home() / 'Library' / 'LaunchAgents' / (LABEL + '.plist')
    logs = Path.home() / 'Library' / 'Logs' / 'FeederboardFlighty'
    try:
        if args.command == 'uninstall':
            if launchctl('print', target, check=False).returncode == 0:
                launchctl('bootout', target)
            plist.unlink(missing_ok=True)
            print('Flighty login agent removed; configuration, logs, and sync state retained.')
            return 0
        if args.command == 'run-now':
            launchctl('kickstart', target)
            print('Sync requested. Use status to check the result.')
            return 0
        settings = load_settings(str(config))
        if args.command == 'status':
            job = launchctl('print', target, check=False)
            report = health_report(settings)
            last_exit = None
            for key in ('state', 'pid', 'last exit code'):
                match = re.search(r'^\s*' + key + r' = (.+)$', job.stdout, re.M)
                if match:
                    print(f'launchd {key}: {match.group(1)}')
                    if key == 'last exit code':
                        last_exit = match.group(1)
            report['sync_healthy'] = report['healthy']
            report['healthy'] = (job.returncode == 0 and report['healthy']
                                 and last_exit in {None, '0'})
            print('LaunchAgent loaded:', job.returncode == 0)
            print('Logs:', logs)
            print(json.dumps(report, indent=2))
            return 0 if report['healthy'] else 1
        # Validate live source access before registering a job; no board writes.
        token = settings['board_token'] or os.getenv(settings['board_token_env'], '')
        BoardClient(settings['board_url'], token)
        if not settings['board_token']:
            raise ValueError('Set board_token in flighty.yaml; a LaunchAgent does not inherit your shell token')
        flights = None
        if args.command == 'repair':
            # A repair process (e.g. a developer tool) may not share Terminal's
            # or the agent's container permission. Only skip source preflight
            # for our existing agent bound to this exact configuration.
            if not plist.is_file():
                raise ValueError('No installed Flighty agent to repair; use install first')
            existing = plistlib.loads(plist.read_bytes())
            arguments = existing.get('ProgramArguments', [])
            if (existing.get('Label') != LABEL or '--config' not in arguments
                    or arguments[arguments.index('--config') + 1:] != [str(config)]):
                raise ValueError('Installed agent uses another configuration; refusing to replace it')
        else:
            flights = read_flights(settings)
        logs.mkdir(parents=True, exist_ok=True, mode=0o700)
        plist.parent.mkdir(parents=True, exist_ok=True)
        launcher = ensure_bundle()
        definition = plistlib.dumps(launchagent(config, settings, logs, launcher=launcher))
        # Our fixed label is the only service this installer replaces.
        if launchctl('print', target, check=False).returncode == 0:
            launchctl('bootout', target)
        descriptor = os.open(plist, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(definition)
        launchctl('enable', target)
        launchctl('bootstrap', domain, str(plist))
        print(f'Installed {plist}; syncs at login and every {settings["interval_seconds"]} seconds.')
        if flights is not None:
            print(f'Live-source preflight found {len(flights)} upcoming records. Logs: {logs}')
        else:
            print(f'Existing agent repaired; live-source access is checked by its next sync. Logs: {logs}')
        print(f'Privacy app: {launcher.parents[2]}; allow this app in Full Disk Access and Local Network.')
        print('Check macos status after the first sync; launchd source permissions may differ from Terminal.')
        return 0
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
        # Never expose SQL rows or authentication values in diagnostics.
        print(f'Flighty LaunchAgent: {error_message(error)}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
