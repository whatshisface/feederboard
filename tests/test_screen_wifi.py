"""Check NetworkManager profile lifecycle without changing host networking."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call

from feederboard.screen.wifi import (
    ACCESS_POINT, ACTIVE, DEVICE, MANAGER, NM, PROFILE, PROPERTIES, SECURITY_SETTING,
    WIFI_SETTING, WIRELESS, NetworkManager, WifiError,
)


class WifiTests(unittest.TestCase):
    def setUp(self):
        self.bus = Mock()
        self.bus.get_name_owner.return_value = ':1.42'
        self.client = NetworkManager(SimpleNamespace(SystemBus=lambda: self.bus,
                                                     ByteArray=bytes, DBusException=OSError))
        self.device = MANAGER + '/Devices/1'
        self.ap_path = MANAGER + '/AccessPoint/1'
        self.profile = MANAGER + '/Settings/1'
        self.active = MANAGER + '/ActiveConnection/1'
        self.ap = dict(Ssid=b'Home', HwAddress='00:11:22:33:44:55', Mode=2,
                       Flags=1, WpaFlags=0, RsnFlags=0x100, Strength=70)
        self.objects = {
            self.device: {DEVICE: dict(State=30, AvailableConnections=[]),
                          WIRELESS: dict(AccessPoints=[self.ap_path], ActiveAccessPoint='/')},
            self.ap_path: {ACCESS_POINT: self.ap},
        }
        self.client.objects = Mock(return_value=self.objects)
        self.network, = self.client.networks(self.objects, [self.device])

    def test_new_profile_only_persists_after_activation(self):
        self.client.call = Mock(side_effect=[(self.profile, self.active, {}), 2, None, False])
        password = " Spaces and 'quotes' \\"
        self.assertEqual(self.client.connect(self.network, password), {'saved': True})
        settings = {
            'connection': {'autoconnect': True},
            WIFI_SETTING: {'ssid': b'Home', 'mode': 'infrastructure'},
            SECURITY_SETTING: {'key-mgmt': 'wpa-psk', 'psk': password},
        }
        self.assertEqual(self.client.call.call_args_list, [
            call(MANAGER, NM, 'AddAndActivateConnection2', 'a{sa{sv}}ooa{sv}',
                 (settings, self.device, self.ap_path, {'persist': 'volatile'})),
            call(self.active, PROPERTIES, 'Get', 'ss', (ACTIVE, 'State')),
            call(self.profile, PROFILE, 'Save'),
            call(self.profile, PROPERTIES, 'Get', 'ss', (PROFILE, 'Unsaved')),
        ])

    def test_failed_activation_discards_only_the_new_profile(self):
        self.client.call = Mock(side_effect=[(self.profile, self.active, {}), 4, None])
        with self.assertRaisesRegex(WifiError, 'Could not connect'):
            self.client.connect(self.network, 'bad-password')
        self.assertEqual([args[2] for args, _ in self.client.call.call_args_list],
                         ['AddAndActivateConnection2', 'Get', 'Delete'])
        self.client.call.assert_called_with(self.profile, PROFILE, 'Delete')

    def test_matching_saved_profile_is_activated_without_password(self):
        self.objects[self.device][DEVICE]['AvailableConnections'] = [self.profile]
        self.client.call = Mock(side_effect=[
            {WIFI_SETTING: {'ssid': b'Home'}, SECURITY_SETTING: {'key-mgmt': 'wpa-psk'}},
            self.active,
            2,
        ])
        self.assertEqual(self.client.connect(self.network, ''), {'saved': True})
        self.assertEqual([args[2] for args, _ in self.client.call.call_args_list],
                         ['GetSettings', 'ActivateConnection', 'Get'])

    def test_changed_network_rejects_password_before_activation(self):
        self.ap['Ssid'] = b'Another network'
        self.client.call = Mock()
        with self.assertRaisesRegex(WifiError, 'network has changed'):
            self.client.connect(self.network, 'some-password')
        self.client.call.assert_not_called()
