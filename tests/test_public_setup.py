"""Exercise first-run settings, help, and writes using only temporary configuration."""
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from feederboard.core.config import (
    AppConfig, CONFIG_KEYS, PROVIDER_ENV, build_parser, load_config, parse_config_args,
)
from feederboard.core.control import ControlState


ROOT = Path(__file__).resolve().parents[1]


class PublicSetupTests(unittest.TestCase):
    def test_full_example_retains_settings_comments_and_empty_key_fields(self):
        template = (ROOT / 'feederboard.example.yaml').read_text()
        with TemporaryDirectory() as folder, patch.dict(os.environ, {'FR24_API_TOKEN': 'runtime-only'}):
            path = Path(folder) / 'board.yaml'
            path.write_text(template)
            original = load_config(str(path))
            control = ControlState(parse_config_args(['--config', str(path)]))
            control.update_config({'brightness': 60}, 0)
            self.assertEqual(load_config(str(path)), dict(original, brightness=60))
            comments = [line for line in template.splitlines() if line.startswith('#')]
            self.assertEqual([line for line in path.read_text().splitlines() if line.startswith('#')], comments)

    def test_moved_config_saves_to_selected_path_and_preserves_explicit_defaults(self):
        with TemporaryDirectory() as folder:
            old = Path(folder) / 'old.yaml'
            new = Path(folder) / 'new.yaml'
            new.write_text(f'config: {old}\nhost: another.local\n')
            control = ControlState(parse_config_args(['--config', str(new)]))
            control.update_config({'brightness': 100}, 0)
            self.assertFalse(old.exists())
            self.assertEqual(load_config(str(new)), {'brightness': 100, 'host': 'another.local'})

    def test_starter_matches_defaults_and_stays_short_after_saving(self):
        starter = ROOT / 'feederboard.starter.yaml'
        values = load_config(str(starter), required=True)
        self.assertEqual(list(values), ['host', 'port', 'latitude', 'longitude', 'display', 'scene'])
        self.assertEqual(values['host'], '127.0.0.1')
        self.assertEqual(AppConfig(**values), AppConfig())
        with TemporaryDirectory() as folder, patch.dict(os.environ, {}, clear=True):
            path = Path(folder) / 'board.yaml'
            path.write_text(starter.read_text())
            config = parse_config_args(['--config', str(path), '--host', 'receiver.local'])
            control = ControlState(config)
            control.update_config({'brightness': 45}, 0)
            self.assertEqual(load_config(str(path)), dict(values, host='receiver.local', brightness=45))

    def test_help_is_short_and_works_even_with_invalid_yaml(self):
        cases = [('led', '--display', '--screen-port'), ('screen', '--screen-port', '--diagnose'),
                 ('panel-test', '--led-rgb-sequence', '--replay')]
        with TemporaryDirectory() as folder, patch.dict(os.environ, {'FR24_API_TOKEN': 'local-secret'}):
            path = Path(folder) / 'bad.yaml'
            path.write_text('host: [broken')
            for frontend, relevant, unrelated in cases:
                for flag in ('--help', '--help-all'):
                    with self.subTest(frontend=frontend, flag=flag):
                        output = StringIO()
                        with redirect_stdout(output), self.assertRaises(SystemExit) as exit:
                            parse_config_args(['--config', str(path), flag], frontend=frontend)
                        self.assertEqual(exit.exception.code, 0)
                        help_text = output.getvalue()
                        self.assertIn(relevant, help_text)
                        self.assertIn('--help-all', help_text)
                        self.assertNotIn('local-secret', help_text)
                        if flag == '--help':
                            self.assertNotIn(unrelated, help_text)
                            self.assertLess(len(help_text.splitlines()), 45)
                        else:
                            self.assertIn('--map-zoom-levels', help_text)
                            self.assertIn('--no-led-rp1-pio', help_text)
                            self.assertIn('--flightaware-monthly-limit-usd', help_text)
            with self.assertRaisesRegex(SystemExit, 'invalid YAML'):
                parse_config_args(['--config', str(path)])

    def test_all_config_options_remain_available_without_help_all(self):
        parser = build_parser()
        self.assertEqual(set(vars(parser.parse_args([]))), CONFIG_KEYS)
        flags = {flag for action in parser._actions for flag in action.option_strings}
        for name in CONFIG_KEYS - {'map_background_brightness'}:
            self.assertIn('--' + name.replace('_', '-'), flags)
        self.assertNotIn('--map-background-brightness', flags)
        args = parser.parse_args(['--map-zoom-levels', '1,2', '--no-map-details'])
        self.assertEqual(args.map_zoom_levels, (1, 2))
        self.assertFalse(args.map_details)

    def test_errors_do_not_dump_the_option_catalog(self):
        error = StringIO()
        with redirect_stderr(error), self.assertRaises(SystemExit):
            parse_config_args(['--config', str(ROOT / 'feederboard.starter.yaml'), '--scene', 'lst'])
        self.assertIn('scene must be', error.getvalue())
        self.assertLess(len(error.getvalue().splitlines()), 5)

    def test_browser_edits_do_not_copy_runtime_provider_keys_to_yaml(self):
        env = {name: 'env-' + key for key, name in PROVIDER_ENV.items()}
        with TemporaryDirectory() as folder, patch.dict(os.environ, env):
            path = Path(folder) / 'board.yaml'
            path.write_text("flightradar_api_key: ''  # from environment\nflightaware_api_key: keep-me\n")
            config = parse_config_args(['--config', str(path), '--flightaware-api-key', 'cli-only'])
            control = ControlState(config)
            control.update_config({'brightness': 55}, 0)
            self.assertEqual(control.config.airframes_api_key, 'env-airframes_api_key')
            self.assertEqual(control.config.flightradar_api_key, 'env-flightradar_api_key')
            self.assertEqual(control.config.flightaware_api_key, 'cli-only')
            self.assertIn('# from environment', path.read_text())
            self.assertEqual(load_config(str(path)), dict(brightness=55, flightradar_api_key='',
                                                          flightaware_api_key='keep-me'))
            control.update_config({'airframes_api_key': 'explicit', 'flightaware_api_key': ''}, 1)
            self.assertEqual(load_config(str(path)), dict(brightness=55, airframes_api_key='explicit',
                                                          flightradar_api_key='', flightaware_api_key=''))
            self.assertEqual(parse_config_args(['--config', str(path)]).airframes_api_key, 'explicit')

    def test_environment_keys_do_not_appear_in_new_files(self):
        env = {name: 'temporary-secret' for name in PROVIDER_ENV.values()}
        with TemporaryDirectory() as folder, patch.dict(os.environ, env):
            path = Path(folder) / 'new.yaml'
            args = build_parser(config_path=str(path)).parse_args([])
            control = ControlState(AppConfig(**vars(args)))
            control.update_config({'board_name': 'Local'}, 0)
            self.assertNotIn('temporary-secret', path.read_text())
            self.assertEqual(load_config(str(path)), {'board_name': 'Local'})
            self.assertTrue(control.snapshot()['configured_secrets']['airframes_api_key'])
