"""Exercise the sudoers installer without touching the host's /etc files."""
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest


INSTALLER = (Path(__file__).resolve().parents[1] / 'systemd'
             / 'install-feederboard-restart-permission.sh')


class ServiceRestartPermissionTests(unittest.TestCase):
    def setUp(self):
        if not Path('/usr/sbin/visudo').is_file() or not Path('/usr/bin/systemctl').is_file():
            self.skipTest('sudo and systemd are required to validate restart permissions')
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.rules = self.root / 'sudoers.d'
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        # Simulate root and a known local account; all other commands remain real.
        identity = self.bin / 'id'
        identity.write_text('''#!/bin/sh
if [ "$#" -eq 1 ] && [ "$1" = -u ]; then
    echo "${TEST_INSTALLER_UID:-0}"
elif [ "$#" -eq 2 ] && [ "$1" = -u ]; then
    case "$2" in
        boarduser|displayuser|ALL|ADMINS) echo 1000 ;;
        root|root_alias) echo 0 ;;
        *) exit 1 ;;
    esac
else
    exit 1
fi
''')
        identity.chmod(0o755)
        # Redirect every destination in a temporary script copy, never in production.
        self.script = self.root / 'installer.sh'
        self.script.write_text(INSTALLER.read_text().replace('/etc/sudoers.d', str(self.rules)))
        self.environment = dict(os.environ, PATH=str(self.bin) + os.pathsep + os.environ['PATH'],
                                SUDO_USER='boarduser')

    def run_installer(self, *arguments):
        return subprocess.run(['sh', str(self.script), *arguments], env=self.environment,
                              text=True, capture_output=True)

    def test_rules_allow_only_exact_restart_commands_and_install_idempotently(self):
        for service in ('feederboard', 'feederboard-screen'):
            with self.subTest(service=service):
                for spelling in (service, service + '.service'):
                    result = self.run_installer(spelling)
                    self.assertEqual(result.returncode, 0, result.stderr)
                rule = self.rules / ('feederboard-restart-' + service + '-boarduser')
                self.assertEqual(rule.stat().st_mode & 0o777, 0o440)
                self.assertEqual(rule.read_text().splitlines()[1],
                                 f'boarduser ALL=(root) NOPASSWD: /usr/bin/systemctl restart '
                                 f'{service}.service, /usr/bin/systemctl restart {service}')
        self.assertEqual(len(list(self.rules.iterdir())), 2)

    def test_rejects_other_services_root_unknown_and_unsafe_users(self):
        for arguments in [('sshd',), ('feederboard', 'root'), ('feederboard', 'root_alias'),
                          ('feederboard', 'missing'), ('feederboard', 'boarduser ALL=(ALL) ALL'),
                          ('feederboard', '../boarduser'), ('feederboard', '#1000'),
                          ('feederboard', ''), ('feederboard', 'ALL'), ('feederboard', 'ADMINS'),
                          ('feederboard', 'boarduser', 'extra')]:
            with self.subTest(arguments=arguments):
                self.assertNotEqual(self.run_installer(*arguments).returncode, 0)
                self.assertFalse(self.rules.exists())

    def test_root_must_select_user_if_not_invoked_via_sudo(self):
        self.environment.pop('SUDO_USER')
        self.assertNotEqual(self.run_installer().returncode, 0)
        self.assertFalse(self.rules.exists())
        result = self.run_installer('feederboard', 'boarduser')
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_non_root_cannot_install(self):
        self.environment['TEST_INSTALLER_UID'] = '1000'
        result = self.run_installer()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Run with sudo', result.stderr)
        self.assertFalse(self.rules.exists())

    def test_failed_validation_preserves_existing_rule_and_removes_temporary_file(self):
        result = self.run_installer()
        self.assertEqual(result.returncode, 0, result.stderr)
        rule = next(self.rules.iterdir())
        before = rule.read_bytes()
        rejecting_validator = self.bin / 'visudo'
        rejecting_validator.write_text('#!/bin/sh\nexit 1\n')
        rejecting_validator.chmod(0o755)
        self.script.write_text(self.script.read_text().replace('/usr/sbin/visudo',
                                                               str(rejecting_validator)))
        self.assertNotEqual(self.run_installer().returncode, 0)
        self.assertEqual(rule.read_bytes(), before)
        self.assertEqual(list(self.rules.iterdir()), [rule])

    def test_service_installers_use_the_checkout_and_selected_account(self):
        checkout = self.root / 'flight board & display % test'
        systemd = checkout / 'systemd'
        shutil.copytree(INSTALLER.parent, systemd)
        (systemd / INSTALLER.name).write_text(self.script.read_text())
        units = self.root / 'units'
        helper = systemd / 'install-service.sh'
        helper.write_text(helper.read_text().replace('/etc/systemd/system', str(units)))
        python = checkout / '.venv' / 'bin' / 'python'
        python.parent.mkdir(parents=True)
        python.touch(mode=0o755)
        (checkout / 'feederboard.yaml').touch()
        systemctl = self.bin / 'systemctl'
        systemctl.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$TEST_SYSTEMCTL_LOG"\n')
        systemctl.chmod(0o755)
        log = self.root / 'systemctl.log'
        self.environment['TEST_SYSTEMCTL_LOG'] = str(log)

        for service, module, username, arguments in (
            ('feederboard', 'feederboard', 'boarduser', []),
            ('feederboard-screen', 'feederboard.screen', 'displayuser', ['displayuser']),
        ):
            with self.subTest(service=service):
                installer = systemd / f'install-{service}-service.sh'
                result = subprocess.run(['sh', str(installer), *arguments], env=self.environment,
                                        text=True, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                unit = (units / f'{service}.service').read_text().splitlines()
                self.assertIn(f'User={username}', unit)
                self.assertIn(f"WorkingDirectory={str(checkout).replace('%', '%%')}", unit)
                self.assertIn(f'ExecStart=/usr/bin/env .venv/bin/python -m {module} --config feederboard.yaml', unit)
                self.assertTrue((self.rules / f'feederboard-restart-{service}-{username}').is_file())
                self.assertIn(f'restart {service}.service', log.read_text().splitlines())

        result = subprocess.run(['sh', str(systemd / 'install-feederboard-service.sh'), 'root'],
                                env=self.environment, text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.rules / 'feederboard-restart-feederboard-root').exists())
