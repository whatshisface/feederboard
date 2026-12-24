"""Local Wi-Fi operations and the system-Python NetworkManager client."""
import json
from pathlib import Path
import re
import secrets
import subprocess
import sys
import threading
import time


NM = 'org.freedesktop.NetworkManager'
MANAGER = '/org/freedesktop/NetworkManager'
DEVICE = NM + '.Device'
WIRELESS = DEVICE + '.Wireless'
ACCESS_POINT = NM + '.AccessPoint'
PROFILE = NM + '.Settings.Connection'
ACTIVE = NM + '.Connection.Active'
PROPERTIES = 'org.freedesktop.DBus.Properties'
SECURITY_SETTING = '802-11-wireless-security'
WIFI_SETTING = '802-11-wireless'
SECURITY = {
    'open': ('Open', None),
    'owe': ('Enhanced Open', 'owe'),
    'personal': ('WPA Personal', 'wpa-psk'),
    'sae': ('WPA3 Personal', 'sae'),
    'unsupported': ('Unsupported security', None),
}


class WifiError(Exception):
    def __init__(self, message, status=503):
        super().__init__(message)
        self.status = status


def run_network_manager(request):
    try:
        result = subprocess.run(
            ['/usr/bin/python3', '-I', str(Path(__file__).resolve())],
            input=json.dumps(request), text=True, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=55, check=True,
        )
        response = json.loads(result.stdout)
    except subprocess.TimeoutExpired:
        raise WifiError('Wi-Fi operation timed out. Scan again to check the connection.') from None
    except (OSError, ValueError, subprocess.CalledProcessError):
        raise WifiError('Wi-Fi management is unavailable on this board.') from None
    if 'error' in response:
        raise WifiError(response['error'], response['status'])
    return response


class Wifi:
    def __init__(self):
        self._lock = threading.Lock()
        self._networks = {}

    def handle(self, action, request):
        if not self._lock.acquire(blocking=False):
            raise WifiError('A Wi-Fi operation is already in progress.', 409)
        try:
            if action == 'scan':
                self._networks.clear()
                networks = run_network_manager({'action': 'scan'})['networks']
                self._networks = {secrets.token_urlsafe(16): network for network in networks}
            else:
                network = self._networks.get(request['id'])
                if network is None:
                    raise WifiError('Scan again and select a Wi-Fi network.', 409)
                result = run_network_manager({'action': 'connect', 'network': network,
                                              'password': request.get('password', '')})
                for candidate in self._networks.values():
                    if candidate['device'] == network['device']:
                        candidate['connected'] = candidate is network
                network['saved'] = result['saved']

            return {'networks': [
                dict(id=key, name=network['name'], signal=network['signal'],
                     connected=network['connected'], saved=network['saved'],
                     supported=network['security'] != 'unsupported',
                     security=SECURITY[network['security']][0],
                     password_required=network['security'] in {'personal', 'sae'})
                for key, network in self._networks.items()
            ]}
        finally:
            self._lock.release()


def security_type(ap):
    # NM80211ApSecurityFlags indicate the advertised key management methods.
    flags = ap['WpaFlags'] | ap['RsnFlags']
    if flags & 0x100:  # PSK, including WPA2/WPA3 transition mode
        return 'personal'
    if flags & 0x400:  # SAE
        return 'sae'
    if flags & 0x1800:  # OWE or OWE transition mode
        return 'owe'
    if not flags and not ap['Flags'] & 1:  # no privacy flag
        return 'open'
    return 'unsupported'


class NetworkManager:
    def __init__(self, dbus):
        self.dbus = dbus
        self.bus = dbus.SystemBus()
        self.owner = self.bus.get_name_owner(NM)

    def call(self, path, interface, method, signature='', args=()):
        return self.bus.call_blocking(self.owner, path, interface, method, signature, args, timeout=4)

    def objects(self):
        return self.call('/org/freedesktop', 'org.freedesktop.DBus.ObjectManager', 'GetManagedObjects')

    def get(self, path, interface, prop):
        return self.call(path, PROPERTIES, 'Get', 'ss', (interface, prop))

    def scan(self):
        objects = self.objects()
        wifi = {path: interfaces[WIRELESS] for path, interfaces in objects.items()
                if WIRELESS in interfaces and interfaces[DEVICE]['State'] >= 30}
        if not wifi:
            raise WifiError('No Wi-Fi adapter is ready. Check that Wi-Fi is enabled in Raspberry Pi OS.')
        pending = {}
        for path, props in wifi.items():
            try:
                self.call(path, WIRELESS, 'RequestScan', 'a{sv}', ({},))
                pending[path] = props['LastScan']
            except self.dbus.DBusException as error:
                # NetworkManager can throttle repeat scans. Use its recent result in that case.
                age = time.clock_gettime(time.CLOCK_BOOTTIME) * 1000 - props['LastScan']
                if not (error.get_dbus_name().endswith('.NotAllowed') and props['LastScan'] >= 0 and age < 15000):
                    raise
        deadline = time.monotonic() + 10
        while pending and time.monotonic() < deadline:
            time.sleep(0.25)
            pending = {path: before for path, before in pending.items()
                       if self.get(path, WIRELESS, 'LastScan') == before}
        if pending:
            raise WifiError('The Wi-Fi scan timed out. Try scanning again.')
        return {'networks': self.networks(self.objects(), wifi)}

    def networks(self, objects, devices):
        networks = {}
        for device in devices:
            interfaces = objects.get(device, {})
            wifi = interfaces.get(WIRELESS, {})
            profiles = self.profiles(objects, interfaces.get(DEVICE, {}))
            for path in wifi.get('AccessPoints', []):
                ap = objects.get(path, {}).get(ACCESS_POINT)
                if not ap or not ap['Ssid'] or ap['Mode'] != 2:  # Infrastructure only
                    continue
                ssid = bytes(ap['Ssid'])
                security = security_type(ap)
                name = ssid.decode('utf-8', errors='replace')
                name = ''.join(character if character.isprintable() else '\ufffd' for character in name)
                connected = path == wifi['ActiveAccessPoint'] and interfaces[DEVICE]['State'] == 100
                network = dict(name=name, ssid=ssid.hex(), security=security, signal=int(ap['Strength']),
                               connected=connected, device=str(device), ap=str(path), bssid=str(ap['HwAddress']),
                               saved=security != 'unsupported' and self.find_profile(profiles, ap, security) is not None,
                               owner=str(self.owner))
                key = (ssid, security)
                previous = networks.get(key)
                if previous is None or self.order(network) < self.order(previous):
                    networks[key] = network
        return sorted(networks.values(), key=self.order)

    @staticmethod
    def order(network):
        return (not network['connected'], -network['signal'], network['name'].casefold())

    def profiles(self, objects, device):
        profiles = {}
        for path in device.get('AvailableConnections', []):
            if objects.get(path, {}).get(PROFILE, {}).get('Unsaved'):
                continue
            try:
                profiles[path] = self.call(path, PROFILE, 'GetSettings')
            except self.dbus.DBusException as error:
                if not error.get_dbus_name().endswith(('.UnknownMethod', '.UnknownObject', '.PermissionDenied')):
                    raise
        return profiles

    @staticmethod
    def find_profile(profiles, ap, security):
        target = SECURITY[security][1]
        for path, settings in profiles.items():
            wifi = settings.get(WIFI_SETTING, {})
            key_mgmt = settings.get(SECURITY_SETTING, {}).get('key-mgmt')
            bssid = wifi.get('bssid')
            if (wifi.get('ssid') == ap['Ssid'] and wifi.get('mode', 'infrastructure') == 'infrastructure'
                    and (not bssid or bytes(bssid).hex(':') == ap['HwAddress'].lower())
                    and (key_mgmt == target or security == 'personal' and key_mgmt == 'sae')):
                return path
        return None

    def connect(self, network, password):
        device, path = network['device'], network['ap']
        objects = self.objects()
        interfaces = objects.get(device, {})
        wifi = interfaces.get(WIRELESS, {})
        ap = objects.get(path, {}).get(ACCESS_POINT)
        if (network['owner'] != self.owner or path not in wifi.get('AccessPoints', []) or not ap
                or bytes(ap['Ssid']).hex() != network['ssid'] or ap['HwAddress'] != network['bssid']
                or ap['Mode'] != 2 or security_type(ap) != network['security']):
            raise WifiError('This network has changed or is out of range. Scan again.', 409)
        security = network['security']
        if security == 'unsupported':
            raise WifiError('This network uses an unsupported security type.', 400)
        profiles = self.profiles(objects, interfaces[DEVICE])
        profile = self.find_profile(profiles, ap, security)
        if path == wifi['ActiveAccessPoint'] and interfaces[DEVICE]['State'] == 100 and not password:
            return {'saved': profile is not None}
        if security in {'personal', 'sae'}:
            if not password and not profile:
                raise WifiError('Enter the Wi-Fi password.', 400)
            if security == 'personal' and password and not (
                8 <= len(password.encode()) <= 63 or re.fullmatch(r'[0-9a-fA-F]{64}', password)
            ):
                raise WifiError('Enter 8–63 bytes for the Wi-Fi password or a valid WPA key.', 400)
        elif password:
            raise WifiError('This network does not need a password.', 400)

        new_profile = None
        if profile and not password:
            active = self.call(MANAGER, NM, 'ActivateConnection', 'ooo', (profile, device, path))
        else:
            settings = {'connection': {'autoconnect': True},
                        WIFI_SETTING: {'ssid': self.dbus.ByteArray(bytes(ap['Ssid'])), 'mode': 'infrastructure'}}
            key_mgmt = SECURITY[security][1]
            if key_mgmt:
                settings[SECURITY_SETTING] = {'key-mgmt': key_mgmt}
                if password:
                    settings[SECURITY_SETTING]['psk'] = password
            new_profile, active, _ = self.call(
                MANAGER, NM, 'AddAndActivateConnection2', 'a{sa{sv}}ooa{sv}',
                (settings, device, path, {'persist': 'volatile'}))
        try:
            self.wait_for_connection(active)
            if new_profile:
                self.call(new_profile, PROFILE, 'Save')
                if self.get(new_profile, PROFILE, 'Unsaved'):
                    raise WifiError('NetworkManager could not save the Wi-Fi connection.')
        except (WifiError, self.dbus.DBusException):
            try:
                if new_profile:
                    self.call(new_profile, PROFILE, 'Delete')
                else:
                    self.call(MANAGER, NM, 'DeactivateConnection', 'o', (active,))
            except self.dbus.DBusException:
                pass  # NetworkManager can already have removed a failed activation.
            raise
        return {'saved': True}

    def wait_for_connection(self, active):
        deadline = time.monotonic() + 35
        while time.monotonic() < deadline:
            try:
                state = self.get(active, ACTIVE, 'State')
            except self.dbus.DBusException as error:
                if not error.get_dbus_name().endswith(('.UnknownMethod', '.UnknownObject')):
                    raise
                break
            if state == 2:  # Activated
                return
            if state >= 3:  # Deactivating or deactivated
                break
            time.sleep(0.25)
        raise WifiError('Could not connect. Check the Wi-Fi password and signal, then try again.', 502)


def main():
    try:
        import dbus
    except ImportError:
        return {'error': 'Wi-Fi management requires NetworkManager and python3-dbus.', 'status': 503}
    try:
        request = json.load(sys.stdin)
        client = NetworkManager(dbus)
        if request['action'] == 'scan':
            return client.scan()
        return client.connect(request['network'], request['password'])
    except WifiError as error:
        return {'error': str(error), 'status': error.status}
    except dbus.DBusException as error:
        # Use error names only. NetworkManager diagnostics can contain settings values.
        name = error.get_dbus_name() or ''
        if name.endswith(('.PermissionDenied', '.AccessDenied')):
            return {'error': 'The board lacks NetworkManager permissions. Check the Wi-Fi setup in the README.', 'status': 503}
        if name.endswith(('.ServiceUnknown', '.NameHasNoOwner', '.NoServer', '.BadAddress')):
            return {'error': 'NetworkManager is unavailable. Check that it is running on the board.', 'status': 503}
        return {'error': 'NetworkManager could not complete the Wi-Fi operation. Scan again and retry.', 'status': 502}


if __name__ == '__main__':
    print(json.dumps(main()))
