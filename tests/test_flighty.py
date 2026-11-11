from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace

from feederboard.flighty.source import FLIGHTY_QUERY, PASSENGER_FLIGHTY_QUERY, extract_flights, inspect_source
from feederboard.flighty.sync import BoardClient, SyncError, synchronize


NOW = datetime(2026, 11, 9, 15, tzinfo=timezone.utc)
QUERY = 'SELECT flight_number, departure_utc, traveler_kind, cancelled FROM journeys'


class ExtractionTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'live.sqlite'
        self.connection = sqlite3.connect(self.path)
        self.addCleanup(self.connection.close)
        self.connection.execute('PRAGMA journal_mode=WAL')
        self.connection.execute('CREATE TABLE journeys(flight_number, departure_utc, traveler_kind, cancelled)')
        self.connection.commit()

    def add(self, number, offset, kind='self', cancelled=0):
        self.connection.execute('INSERT INTO journeys VALUES(?,?,?,?)',
                                (number, (NOW + timedelta(days=offset)).isoformat(), kind, cancelled))
        self.connection.commit()

    def test_filters_seven_day_window_passengers_cancelled_and_deduplicates(self):
        for values in [('AA 123', 0), ('AA 123', 0), ('UA456', 6, 'friend'),
                       ('DL999', 7), ('DL888', -0.1), ('WN111', 2, 'watched'),
                       ('AA222', 2, 'self', 1)]:
            self.add(*values)
        before = self.path.read_bytes()
        flights = extract_flights(self.path, QUERY, now=NOW)
        self.assertEqual([(flight.number, flight.traveler_kind) for flight in flights],
                         [('AA123', 'self'), ('UA456', 'friend')])
        self.assertEqual(before, self.path.read_bytes())

    def test_live_reader_includes_committed_wal_records(self):
        self.add('DL123', 1, 'friend')
        self.assertTrue(Path(str(self.path) + '-wal').exists())
        self.assertEqual(extract_flights(self.path, QUERY, now=NOW)[0].number, 'DL123')

    def test_invalid_dates_fail_instead_of_clearing_priorities(self):
        self.connection.execute("INSERT INTO journeys VALUES('AA123','2026-11-10T10:00:00','self',0)")
        self.connection.commit()
        with self.assertRaisesRegex(ValueError, 'UTC offset'):
            extract_flights(self.path, QUERY, now=NOW)

    def test_write_query_is_rejected(self):
        with self.assertRaises(sqlite3.OperationalError):
            extract_flights(self.path, 'DELETE FROM journeys RETURNING *', now=NOW)

    def test_inspect_reports_schema_without_private_rows(self):
        self.add('AA123', 1)
        report = inspect_source(self.directory.name)
        self.assertIn('flight_number', report[0]['tables']['journeys'])
        self.assertNotIn('AA123', json.dumps(report))

    def test_requires_verified_source_projection(self):
        with self.assertRaisesRegex(ValueError, 'source_query'):
            extract_flights(self.path, '', now=NOW)
        with self.assertRaisesRegex(ValueError, 'cancelled'):
            extract_flights(self.path, 'SELECT flight_number FROM journeys', now=NOW)

    def test_explicit_apple_timestamp_epoch(self):
        self.connection.execute('INSERT INTO journeys VALUES(?,?,?,?)',
                                ('BA123', (NOW - datetime(2001, 1, 1, tzinfo=timezone.utc)).total_seconds(), 'self', 0))
        self.connection.commit()
        self.assertEqual(extract_flights(self.path, QUERY, 'apple', now=NOW)[0].departure, NOW)


class FlightySchemaTests(unittest.TestCase):
    """Minimal fixtures retain the actual inspected Flighty join/column names."""

    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'MainFlightyDatabase.db'
        self.connection = sqlite3.connect(self.path)
        self.addCleanup(self.connection.close)
        self.connection.executescript('''
            CREATE TABLE Account(id, rawKind, rawStatus);
            CREATE TABLE User(accountId, remoteId);
            CREATE TABLE Airline(id, accountId, iata, icao);
            CREATE TABLE ConnectedFriendRelationship(accountId, senderUserId,
                receiverUserId, senderHidingFlights, deleted);
            CREATE TABLE Flight(id, accountId, airlineId, number,
                departureScheduleGateOriginal, lastKnownDepartureDate, isCancelled, deleted);
            CREATE TABLE ManualFlight(id, accountId, airlineId, number,
                departureScheduleGateOriginal, lastKnownDepartureDate, isCancelled, deleted);
            CREATE TABLE UserFlight(accountId, userId, flightId, isRandom,
                isMyFlight, isArchived, deleted, importSource);
            CREATE TABLE UserManualFlight(accountId, userId, flightId,
                isMyFlight, isArchived, deleted, importSource);
            INSERT INTO Account VALUES(1, 'main', 'enabled');
            INSERT INTO Account VALUES(2, 'delegated', 'enabled');
            INSERT INTO User VALUES(1, 'me');
            INSERT INTO User VALUES(2, 'other-account');
            INSERT INTO Airline VALUES('american', 1, 'AA', 'AAL');
            INSERT INTO Airline VALUES('icao-only', 1, '', 'UAL');
            INSERT INTO Airline VALUES('other-airline', 2, 'BA', 'BAW');
            INSERT INTO ConnectedFriendRelationship VALUES(1, 'friend', 'me', 0, NULL);
            INSERT INTO ConnectedFriendRelationship VALUES(1, 'hidden', 'me', 1, NULL);
            INSERT INTO ConnectedFriendRelationship VALUES(1, 'removed', 'me', 0, 1);
            INSERT INTO ConnectedFriendRelationship VALUES(1, 'me', 'outgoing-only', 0, NULL);
        ''')

    def add(self, number, user='me', *, my_flight=1, archived=0, random=0,
            cancelled=0, membership_deleted=None, flight_deleted=None, manual=False,
            airline='american', account=1, original=True, import_source='MANUAL'):
        departure = (NOW + timedelta(days=1)).timestamp()
        table = 'ManualFlight' if manual else 'Flight'
        self.connection.execute(f'INSERT INTO {table} VALUES(?,?,?,?,?,?,?,?)',
            (number, account, airline, number, departure if original else None,
             departure, cancelled, flight_deleted))
        if manual:
            self.connection.execute('INSERT INTO UserManualFlight VALUES(?,?,?,?,?,?,?)',
                (account, user, number, my_flight, archived, membership_deleted, import_source))
        else:
            self.connection.execute('INSERT INTO UserFlight VALUES(?,?,?,?,?,?,?,?)',
                (account, user, number, random, my_flight, archived, membership_deleted, import_source))
        self.connection.commit()

    def flights(self):
        return extract_flights(self.path, FLIGHTY_QUERY, 'unix', now=NOW)

    def test_actual_membership_join_includes_manual_tracking_but_excludes_hidden_and_unrelated(self):
        self.add('100')
        self.add('101', 'friend')
        self.add('102', 'hidden')
        self.add('103', 'removed')
        self.add('104', 'stranger')
        self.add('105', 'outgoing-only')
        self.add('106', my_flight=0)
        self.add('107', random=1)
        self.assertEqual([(flight.number, flight.traveler_kind) for flight in self.flights()],
                         [('AA100', 'self'), ('AA101', 'friend'), ('AA106', 'friend')])

    def test_strict_passenger_query_excludes_locally_tracked_nonpersonal_flight(self):
        self.add('4582', my_flight=0)
        self.assertEqual(self.flights()[0].number, 'AA4582')
        self.assertEqual(extract_flights(self.path, PASSENGER_FLIGHTY_QUERY, 'unix', now=NOW), [])

    def test_tracked_flights_still_respect_import_source_random_deleted_archive_and_cancel_flags(self):
        self.add('100', my_flight=0, random=1)
        self.add('101', my_flight=0, archived=1)
        self.add('102', my_flight=0, cancelled=1)
        self.add('103', my_flight=0, membership_deleted=1)
        self.add('104', my_flight=0, flight_deleted=1)
        self.add('105', my_flight=0, import_source='TRIPIT')
        self.add('106', 'stranger', my_flight=0)
        self.add('107', 'friend', my_flight=0)
        self.assertEqual(self.flights(), [])

    def test_tracked_manual_flight_is_classified_as_friend(self):
        self.add('100', my_flight=0, manual=True)
        self.assertEqual(self.flights()[0].traveler_kind, 'friend')

    def test_settings_select_strict_mode_and_reject_quoted_boolean(self):
        from feederboard.flighty.app import load_settings, read_flights

        self.add('4582', my_flight=0)
        departure = (datetime.now(timezone.utc) + timedelta(days=2)).timestamp()
        self.connection.execute('UPDATE Flight SET departureScheduleGateOriginal=?', (departure,))
        self.connection.commit()
        config = Path(self.directory.name) / 'settings.yaml'
        config.write_text('source_root: .\ninclude_manually_tracked_flights: false\n')
        self.assertEqual(read_flights(load_settings(config)), [])
        config.write_text('source_root: .\ninclude_manually_tracked_flights: true\n')
        self.assertEqual(read_flights(load_settings(config))[0].number, 'AA4582')
        config.write_text('include_manually_tracked_flights: "false"\n')
        with self.assertRaisesRegex(ValueError, 'true or false'):
            load_settings(config)

    def test_removed_archived_cancelled_and_delegated_records_are_excluded(self):
        self.add('100', archived=1)
        self.add('101', cancelled=1)
        self.add('102', membership_deleted=1)
        self.add('103', flight_deleted=1)
        self.add('104', user='other-account', account=2, airline='other-airline')
        self.assertEqual(self.flights(), [])

    def test_manual_flights_fallback_epoch_and_icao_airline_prefix(self):
        self.add('100', 'friend', manual=True, original=False, airline='icao-only')
        self.add('101', manual=True, cancelled=1)
        self.assertEqual([(flight.number, flight.traveler_kind) for flight in self.flights()],
                         [('UAL100', 'friend')])

    def test_preview_cli_can_override_live_root_without_rewriting_config(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from feederboard.flighty.app import main

        self.add('100', 'friend')
        # Use a future fixture date so preview's real clock includes this record.
        departure = (datetime.now(timezone.utc) + timedelta(days=1)).timestamp()
        self.connection.execute('UPDATE Flight SET departureScheduleGateOriginal=?', (departure,))
        self.connection.commit()
        config = Path(self.directory.name) / 'flighty.yaml'
        config.write_text('source_root: /unreadable-live-folder\n')
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(['preview', '--config', str(config), '--source-root', self.directory.name]), 0)
        self.assertEqual(json.loads(output.getvalue())[0]['flight_number'], 'AA100')
        self.assertEqual(config.read_text(), 'source_root: /unreadable-live-folder\n')


class SynchronizationTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'state.json'
        self.client = Mock(url='http://10.0.1.180:8080')

    def save(self, owned):
        self.path.write_text(json.dumps(dict(board_url=self.client.url, owned=owned)))

    def snapshot(self, priorities, revision=0):
        return dict(config=dict(priority_flights=priorities), revision=revision)

    def test_expires_only_owned_entries_and_sends_priority_only_patch(self):
        self.save(['AA123'])
        self.client.request.side_effect = [self.snapshot(['MANUAL1', 'AA123'], 4), {'ok': True}]
        self.assertTrue(synchronize(self.client, ['UA456'], self.path))
        self.client.request.assert_called_with('/api/config', dict(config=dict(priority_flights=['MANUAL1', 'UA456']), revision=4))
        self.assertEqual(json.loads(self.path.read_text())['owned'], ['UA456'])
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_does_not_claim_matching_manual_priority_or_rewrite_unchanged_board(self):
        self.client.request.return_value = self.snapshot(['AA123'])
        self.assertFalse(synchronize(self.client, ['AA123'], self.path))
        self.assertEqual(json.loads(self.path.read_text())['owned'], [])
        self.assertEqual(self.client.request.call_count, 1)

    def test_revision_retry_preserves_new_manual_edit(self):
        self.client.request.side_effect = [self.snapshot([]), SyncError('revision conflict'),
                                           self.snapshot(['MANUAL1'], 1), {'ok': True}]
        synchronize(self.client, ['AA123'], self.path)
        self.client.request.assert_called_with('/api/config', dict(config=dict(priority_flights=['MANUAL1', 'AA123']), revision=1))

    def test_ambiguous_remote_failure_keeps_intent_for_recovery(self):
        self.client.request.side_effect = [self.snapshot([]), SyncError('timeout')]
        with self.assertRaises(SyncError):
            synchronize(self.client, ['AA123'], self.path)
        self.assertEqual(json.loads(self.path.read_text())['owned'], ['AA123'])

    def test_empty_successful_source_removes_only_managed_priorities(self):
        self.save(['AA123'])
        self.client.request.side_effect = [self.snapshot(['AA123', 'MANUAL1']), {'ok': True}]
        synchronize(self.client, [], self.path)
        self.assertEqual(self.client.request.call_args.args[1]['config']['priority_flights'], ['MANUAL1'])

    def test_different_board_cannot_use_same_ownership(self):
        self.path.write_text(json.dumps(dict(board_url='http://different:8080', owned=[])))
        with self.assertRaises(SyncError):
            synchronize(self.client, [], self.path)
        self.client.request.assert_not_called()

    def test_token_and_url_validation(self):
        for url, token in [('http://board:8080/path', 'secret'), ('http://user:pass@board', 'secret'),
                           ('http://board', ''), ('http://board', 'bad\nvalue')]:
            with self.assertRaises(ValueError):
                BoardClient(url, token)


class HealthTests(unittest.TestCase):
    def setUp(self):
        from feederboard.flighty.app import load_settings

        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.config = Path(self.directory.name) / 'flighty.yaml'
        self.config.write_text('board_token: private-test-token\n')
        self.settings = load_settings(self.config)

    def test_empty_success_is_healthy_and_status_command_never_reads_source_or_board(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from feederboard.flighty.app import main, sync_once
        from feederboard.flighty.health import health_report

        with patch('feederboard.flighty.app.BoardClient'), \
             patch('feederboard.flighty.app.read_flights', return_value=[]) as source, \
             patch('feederboard.flighty.app.synchronize', return_value=False), redirect_stdout(StringIO()):
            sync_once(self.settings)
        source.assert_called_once()
        report = health_report(self.settings)
        self.assertTrue(report['healthy'])
        self.assertEqual(report['last_success_priorities'], [])
        self.assertNotIn('private-test-token', json.dumps(report))
        with patch('feederboard.flighty.app.read_flights') as source, \
             patch('feederboard.flighty.app.BoardClient') as board, redirect_stdout(StringIO()):
            self.assertEqual(main(['status', '--config', str(self.config)]), 0)
        source.assert_not_called()
        board.assert_not_called()

    def test_failure_preserves_last_success_and_is_unhealthy_without_private_sql(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from feederboard.flighty.app import sync_once
        from feederboard.flighty.health import health_report

        with patch('feederboard.flighty.app.BoardClient'), \
             patch('feederboard.flighty.app.read_flights', return_value=[]), \
             patch('feederboard.flighty.app.synchronize', return_value=False), redirect_stdout(StringIO()):
            sync_once(self.settings)
        first = health_report(self.settings)
        with patch('feederboard.flighty.app.BoardClient'), \
             patch('feederboard.flighty.app.read_flights', side_effect=sqlite3.OperationalError('private SQL data')), \
             patch('feederboard.flighty.app.synchronize') as sync:
            with self.assertRaises(sqlite3.Error):
                sync_once(self.settings)
        sync.assert_not_called()
        report = health_report(self.settings)
        self.assertFalse(report['healthy'])
        self.assertEqual(report['last_success_at'], first['last_success_at'])
        self.assertEqual(report['error'], 'OperationalError')
        self.assertNotIn('private SQL data', json.dumps(report))

    def test_missing_or_stale_success_is_not_healthy(self):
        from feederboard.flighty.health import begin_attempt, finish_attempt, health_report

        self.assertFalse(health_report(self.settings)['healthy'])
        status = begin_attempt(self.settings)
        self.assertFalse(health_report(self.settings)['healthy'])
        finish_attempt(self.settings, status, priorities=['AA4582'])
        fresh = health_report(self.settings)
        later = datetime.fromisoformat(fresh['last_success_at']) + timedelta(seconds=901)
        self.assertFalse(health_report(self.settings, now=later)['healthy'])
        self.assertEqual(Path(self.settings['status_file']).stat().st_mode & 0o777, 0o600)

    def test_launchagent_preserves_venv_path_and_contains_no_credentials(self):
        import plistlib
        from feederboard.flighty.macos import launchagent

        with patch('feederboard.flighty.macos.sys.executable', '/path with spaces/.venv/bin/python'):
            definition = launchagent(self.config, self.settings, Path('/tmp/test logs'))
        self.assertEqual(definition['ProgramArguments'][0], '/path with spaces/.venv/bin/python')
        self.assertEqual(definition['ProgramArguments'][4], 'sync')
        self.assertEqual(definition['StartInterval'], 300)
        self.assertTrue(definition['RunAtLoad'])
        self.assertNotIn('KeepAlive', definition)
        encoded = plistlib.dumps(definition)
        self.assertEqual(plistlib.loads(encoded), definition)
        self.assertNotIn(b'private-test-token', encoded)

    def test_source_preflight_failure_does_not_install_an_agent(self):
        from contextlib import redirect_stderr
        from io import StringIO
        from feederboard.flighty.macos import main

        output = StringIO()
        with patch('feederboard.flighty.macos.sys.platform', 'darwin'), \
             patch('feederboard.flighty.macos.read_flights', side_effect=sqlite3.OperationalError('private SQL data')), \
             patch('feederboard.flighty.macos.launchctl') as launchctl, redirect_stderr(output):
            self.assertEqual(main(['install', '--config', str(self.config)]), 1)
        launchctl.assert_not_called()
        self.assertNotIn('private SQL data', output.getvalue())

    def test_launchd_failure_overrides_a_recent_foreground_success(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from feederboard.flighty.health import begin_attempt, finish_attempt
        from feederboard.flighty.macos import main

        finish_attempt(self.settings, begin_attempt(self.settings), priorities=[])
        failed_job = SimpleNamespace(returncode=0, stdout='state = not running\nlast exit code = 1\n')
        output = StringIO()
        with patch('feederboard.flighty.macos.sys.platform', 'darwin'), \
             patch('feederboard.flighty.macos.launchctl', return_value=failed_job), redirect_stdout(output):
            self.assertEqual(main(['status', '--config', str(self.config)]), 1)
        self.assertIn('"healthy": false', output.getvalue())
        self.assertIn('"sync_healthy": true', output.getvalue())


class HttpIntegrationTests(unittest.TestCase):
    def test_sync_uses_real_board_auth_revision_and_persistence(self):
        from feederboard.core.config import AppConfig, load_config
        from feederboard.core.control import ControlState
        from feederboard.led.web import ControlServer

        with TemporaryDirectory() as directory:
            config_path = Path(directory) / 'board.yaml'
            state_path = Path(directory) / 'ownership.json'
            control = ControlState(AppConfig(config=str(config_path), brightness=42,
                                              priority_flights=('MANUAL1',)))
            try:
                server = ControlServer(control, SimpleNamespace(web_host='127.0.0.1',
                                                                 web_port=0, web_token='test-token'))
            except PermissionError:
                self.skipTest('Sandbox blocks loopback sockets')
            try:
                client = BoardClient('http://127.0.0.1:' + str(server.httpd.server_address[1]), 'test-token')
                self.assertTrue(synchronize(client, ['AA123', 'UA456'], state_path))
                self.assertEqual(load_config(str(config_path))['priority_flights'], ('MANUAL1', 'AA123', 'UA456'))
                self.assertEqual(control.settings()[0].brightness, 42)
                self.assertEqual(control.settings()[1], 1)
                self.assertFalse(synchronize(client, ['AA123', 'UA456'], state_path))
                self.assertEqual(control.settings()[1], 1)
                self.assertTrue(synchronize(client, [], state_path))
                self.assertEqual(control.settings()[0].priority_flights, ('MANUAL1',))
                with self.assertRaisesRegex(SyncError, 'HTTP 401'):
                    synchronize(BoardClient(client.url, 'incorrect-token'), ['BA1'], state_path)
            finally:
                server.close()


if __name__ == '__main__':
    unittest.main()
