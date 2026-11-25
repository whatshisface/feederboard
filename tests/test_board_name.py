from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from feederboard.core.config import AppConfig, build_parser, load_config
from feederboard.core.control import ControlState
from feederboard.core.peer_cache import PeerCache, SERVICE


class BoardNameTests(unittest.TestCase):
    def test_validates_and_normalizes_name(self):
        self.assertEqual(AppConfig().board_name, 'Feederboard')
        self.assertEqual(AppConfig(board_name=' Kitchen Board ').board_name, 'Kitchen Board')
        self.assertEqual(AppConfig(board_name='é' * 31).board_name, 'é' * 31)
        for name in ['', '   ', 'a' * 64, 'é' * 32, 'bad\nname', 'bad\x00name', 123]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                AppConfig(board_name=name)
        args = build_parser().parse_args(['--board-name', 'Kitchen'])
        self.assertEqual(args.board_name, 'Kitchen')

    def test_api_save_persists_name_and_rejects_invalid_update(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'board.yaml'
            control = ControlState(AppConfig(config=str(path)))
            control.update_config({'board_name': 'Kitchen Board'}, 0)
            self.assertEqual(control.snapshot()['config']['board_name'], 'Kitchen Board')
            self.assertEqual(load_config(str(path))['board_name'], 'Kitchen Board')
            with self.assertRaises(ValueError):
                control.update_config({'board_name': ''}, 1)
            self.assertEqual(control.revision, 1)
            self.assertEqual(load_config(str(path))['board_name'], 'Kitchen Board')

    def test_advertisement_uses_name_and_preserves_cache_identity(self):
        peer = PeerCache(AppConfig(board_name='Kitchen Board', peer_host='192.168.1.25', peer_token='test-peer-token-with-32-characters-minimum'))
        peer.node = 'a' * 32
        peer._server = Mock(server_port=8787)
        with patch('zeroconf.Zeroconf') as zc, patch('zeroconf.ServiceBrowser'):
            peer._start_discovery()
            info = zc.return_value.register_service.call_args.args[0]
            self.assertEqual(info.name, 'Kitchen Board.' + SERVICE)
            self.assertEqual(info.properties[b'node'], b'a' * 32)
            self.assertEqual(info.port, 8787)
            self.assertTrue(zc.return_value.register_service.call_args.kwargs['allow_name_change'])
            peer._browser.cancel()
            peer._zc.close()
