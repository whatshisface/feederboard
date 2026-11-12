"""Build a small selectable app with its own privacy identity, not a Python copy."""
import hashlib
import os
from pathlib import Path
import plistlib
import subprocess
import tempfile


BUNDLE_ID = 'local.feederboard.flighty'
BUNDLE_NAME = 'Feederboard Flighty.app'


def run_tool(arguments):
    result = subprocess.run(arguments, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(f'{Path(arguments[0]).name} failed: {result.stderr.strip()}')


def ensure_bundle(applications=None):
    applications = applications or Path.home() / 'Applications'
    bundle = applications / BUNDLE_NAME
    info_path = bundle / 'Contents' / 'Info.plist'
    executable = bundle / 'Contents' / 'MacOS' / 'FlightySync'
    source = Path(__file__).with_name('launcher.c')
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    existing = {}
    if bundle.exists():
        if not info_path.is_file():
            raise ValueError('An unrelated app occupies the Flighty app-bundle path')
        existing = plistlib.loads(info_path.read_bytes())
        if existing.get('CFBundleIdentifier') != BUNDLE_ID:
            raise ValueError('An unrelated app occupies the Flighty app-bundle path')
    if executable.is_file() and existing.get('FeederboardLauncherSHA256') == digest:
        run_tool(['/usr/bin/codesign', '--verify', '--deep', str(bundle)])
    else:
        executable.parent.mkdir(parents=True, exist_ok=True)
        # Compile a new Mach-O, with its own UUID, rather than copying Python's
        # executable/UUID and confusing macOS privacy's application identity.
        with tempfile.TemporaryDirectory(prefix='flighty-launcher-') as directory:
            compiled = Path(directory) / 'FlightySync'
            run_tool(['/usr/bin/clang', '-Wall', '-Wextra', '-O2', str(source), '-o', str(compiled)])
            # The temporary directory and ~/Applications may be different volumes.
            descriptor, staging = tempfile.mkstemp(prefix='.FlightySync-', dir=executable.parent)
            with os.fdopen(descriptor, 'wb') as stream:
                stream.write(compiled.read_bytes())
            os.chmod(staging, 0o755)
            os.replace(staging, executable)
        info = dict(CFBundleIdentifier=BUNDLE_ID, CFBundleName='Feederboard Flighty',
                    CFBundleDisplayName='Feederboard Flighty', CFBundleExecutable='FlightySync',
                    CFBundlePackageType='APPL', CFBundleVersion='1', LSUIElement=True,
                    NSLocalNetworkUsageDescription='Sync upcoming Flighty flights to your LED flight board on the local network.',
                    FeederboardLauncherSHA256=digest)
        info_path.write_bytes(plistlib.dumps(info))
        run_tool(['/usr/bin/codesign', '--force', '--sign', '-', '--identifier', BUNDLE_ID, str(bundle)])
    register = '/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister'
    run_tool([register, '-f', str(bundle)])
    return executable
