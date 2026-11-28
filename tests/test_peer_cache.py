"""Peer data never touches SQLite until authentication and schema validation pass."""
from contextlib import ExitStack
from dataclasses import replace
import copy
import json
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from feederboard.core.cache import CacheDatabase, ON_DEMAND_FLIGHT_CACHE_SECONDS, SHORT_FLIGHT_CACHE_SECONDS
from feederboard.core.config import AppConfig, build_parser, load_config
from feederboard.core.control import ControlState
from feederboard.core.marketing import MarketingCarrierResolver, SelectedFlightResolver
from feederboard.core.models import FlightMetadata
from feederboard.core.peer_cache import PeerCache, discovery_properties
from feederboard.core.peer_protocol import Authentication, PATH, MAX_BODY, decode, encode
from feederboard.core import peer_records as records

TOKEN = 'example-peer-secret-with-32-characters-minimum'


def config(path, **values):
    return AppConfig(peer_enabled=True, peer_token=TOKEN, peer_discovery=False,
                     cache_database_file=str(path), **values)


def unused_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


class AuthenticationTests(unittest.TestCase):
    def test_mutual_authentication_tamper_nonce_time_and_replay(self):
        client, server = Authentication(TOKEN), Authentication(TOKEN)
        body = b'{"version":1}'
        headers = client.sign('request', body)
        nonce = server.verify('request', headers, body)
        with self.assertRaises(ValueError):
            server.verify('request', headers, body)
        response = server.sign('response', b'{}', nonce)
        self.assertEqual(client.verify('response', response, b'{}', nonce=nonce), nonce)
        for role, verifier, supplied, data, args in (
            ('request', Authentication(TOKEN), headers, b'changed', {}),
            ('request', Authentication('other-secret-with-enough-characters'), headers, body, {}),
            ('response', client, response, b'{}', {'nonce': 'f' * 32}),
            ('response', client, response, b'{}', {'nonce': nonce, 'status': 404}),
            ('response', client, headers, body, {'nonce': nonce}),
        ):
            with self.subTest(role=role, data=data), self.assertRaises(ValueError):
                verifier.verify(role, supplied, data, **args)
        with patch('feederboard.core.peer_protocol.time.time', return_value=time.time() + 200), self.assertRaises(ValueError):
            Authentication(TOKEN).verify('request', headers, body)
        self.assertNotIn(TOKEN, str(headers))

    def test_json_duplicate_fields_and_nonfinite_values_rejected(self):
        for value in (b'{"version":1,"version":2}', b'{"x":NaN}', b'[' * (MAX_BODY + 1)):
            with self.subTest(value=value[:40]), self.assertRaises(ValueError):
                decode(value)

    def test_peer_configuration_validation_and_secret_redaction(self):
        for values in (dict(peer_enabled=True), dict(peer_token='short', peer_enabled=True),
                       dict(peer_port=0), dict(peer_port=True), dict(peer_host='bad'),
                       dict(peer_addresses=['8.8.8.8:80']), dict(peer_addresses=['http://127.0.0.1:8787']),
                       dict(peer_addresses=[{}]), dict(peer_token='bad secret'),
                       dict(peer_enabled=True, peer_token=TOKEN, web_token=TOKEN)):
            with self.subTest(values=values), self.assertRaises(ValueError):
                AppConfig(**values)
        control = ControlState(config('unused'))
        snapshot = control.snapshot()
        self.assertNotIn('peer_token', snapshot['config'])
        self.assertNotIn(TOKEN, json.dumps(snapshot))
        self.assertTrue(snapshot['configured_secrets']['peer_token'])
        args = build_parser().parse_args(['--peer-addresses', '127.0.0.1:8787,192.168.1.3:8787'])
        self.assertEqual(AppConfig(**vars(args)).peer_addresses, ('127.0.0.1:8787', '192.168.1.3:8787'))


class RecordTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.source = CacheDatabase(str(Path(self.directory.name) / 'source.db'), None, None)
        self.target = CacheDatabase(str(Path(self.directory.name) / 'target.db'), None, None)
        self.addCleanup(self.source.close)
        self.addCleanup(self.target.close)
        self.origin = records.initialize(self.source)
        records.initialize(self.target)
        self.expiry = time.time() + 1000
        self.source.put_flight('RPA4570', FlightMetadata('AAL', 'DCA', 'BOS', 'E175',
                               marketed_ident='AAL4570', source='flightradar24'), self.expiry)
        self.source.put_aircraft('A4E8EF', 'E175', 'N415YX')
        self.source.put_airport('KDCA', 'DCA', 'Ronald Reagan Washington National Airport')
        self.wanted = records.query('RPA4570', 'A4E8EF', ['KDCA'])

    def exported(self):
        # JSON wire format turns dataclass tuples into arrays.
        return decode(encode(records.export_records(self.source._connection, self.wanted, self.origin)))

    def test_all_metadata_imports_without_extending_expiry_or_aircraft_time(self):
        payload = self.exported()
        imported_at = time.time()
        with patch('feederboard.core.peer_records.time.time', return_value=imported_at):
            changed = records.import_records(self.target, payload, self.wanted, max_flight_seconds=3000)
        self.assertEqual(changed, 3)
        self.assertEqual(self.target.get_flight('RPA4570').marketed_ident, 'AAL4570')
        self.assertEqual(self.target.get_aircraft('A4E8EF'), ('E175', 'N415YX'))
        self.assertEqual(self.target.get_airport_metadata('KDCA'), ('DCA', 'Ronald Reagan Washington National Airport'))
        self.assertEqual(self.target._connection.execute('SELECT expires_at FROM flight_metadata').fetchone()[0], self.expiry)
        for table in ('flight_metadata', 'airport_metadata'):
            self.assertEqual(self.target._connection.execute(f'SELECT updated_at FROM {table}').fetchone()[0], imported_at)
        self.assertEqual(self.target._connection.execute('SELECT updated_at FROM aircraft_metadata').fetchone()[0],
                         payload['aircraft'][0]['updated_at'])
        relayed = records.export_records(self.target._connection, self.wanted, records.initialize(self.target))
        self.assertEqual(relayed['flights'][0]['origin_node'], self.origin)
        self.assertEqual(relayed['flights'][0]['expires_at'], self.expiry)
        self.assertEqual(records.import_records(self.target, payload, self.wanted, max_flight_seconds=3000), 0)

    def test_peer_exports_use_saved_expiry_and_new_imports_cap_the_lifetime(self):
        for callsign, carrier, lifetime in (('XBABC', 'XBA', SHORT_FLIGHT_CACHE_SECONDS),
                                            ('EJA121', 'EJA', ON_DEMAND_FLIGHT_CACHE_SECONDS)):
            with self.subTest(callsign=callsign):
                flight = FlightMetadata(carrier, 'DCA', 'BOS')
                now, expiry = time.time(), time.time() + 172800
                self.source.put_flight(callsign, flight, expiry)
                # An existing supplier row can have an older, longer lifetime.
                with self.source._connection as db:
                    db.execute('UPDATE flight_metadata SET expires_at=?, updated_at=? WHERE callsign=?',
                               (expiry, now - 172800, callsign))
                self.wanted = records.query(callsign)
                payload = self.exported()
                self.assertEqual(payload['flights'][0]['expires_at'], expiry)
                with patch('feederboard.core.peer_records.time.time', return_value=now):
                    self.assertEqual(records.import_records(self.target, payload, self.wanted,
                                                            max_flight_seconds=172800), 1)
                self.assertEqual(self.target._connection.execute(
                    'SELECT expires_at FROM flight_metadata WHERE callsign=?', (callsign,)).fetchone()[0], now + lifetime)

    def test_existing_local_records_win_and_partial_conflicts_are_not_combined(self):
        self.target.put_flight('RPA4570', FlightMetadata('UAL', 'IAD', None), self.expiry + 100)
        self.target.put_aircraft('A4E8EF', 'B738', 'N99999')
        self.target.put_airport('KDCA', 'XYZ', 'Local name')
        self.assertEqual(records.import_records(self.target, self.exported(), self.wanted, max_flight_seconds=3000), 0)
        self.assertEqual(self.target.get_flight('RPA4570').origin, 'IAD')
        self.assertIsNone(self.target.get_flight('RPA4570').destination)
        self.assertEqual(self.target.get_aircraft('A4E8EF'), ('B738', 'N99999'))
        self.assertEqual(self.target.get_airport('KDCA'), 'XYZ')

    def test_gap_fill_keeps_local_identity_and_caps_flight_expiry(self):
        self.target.put_flight('RPA4570', FlightMetadata('RPA', 'DCA', None), self.expiry + 100)
        records.import_records(self.target, self.exported(), self.wanted, max_flight_seconds=100)
        result = self.target.get_flight('RPA4570')
        self.assertEqual((result.marketing_icao, result.origin, result.destination), ('RPA', 'DCA', 'BOS'))
        self.assertEqual(self.target._connection.execute('SELECT expires_at FROM flight_metadata').fetchone()[0], self.expiry)

    def test_new_expiry_is_capped_by_receiver_policy(self):
        records.import_records(self.target, self.exported(), self.wanted, max_flight_seconds=10)
        self.assertLessEqual(self.target._connection.execute('SELECT expires_at FROM flight_metadata').fetchone()[0], time.time() + 10)

    def test_bad_batch_is_rejected_atomically_and_sql_never_executed(self):
        mutations = [
            lambda p: p['flights'][0].update(expires_at=time.time() - 1),
            lambda p: p['flights'][0].update(expires_at=float('inf')),
            lambda p: p['flights'][0].update(expires_at=10 ** 1000),
            lambda p: p['aircraft'][0].update(updated_at=10 ** 1000),
            lambda p: p['aircraft'][0].update(registration="'); DROP TABLE aircraft_metadata; --"),
            lambda p: p['airports'][0].update(name='bad\x00name'),
            lambda p: p['flights'][0]['metadata'].update(hex_id='A4E8EF'),
            lambda p: p['aircraft'][0].update(key='000000'),
            lambda p: p.update(api_keys=['secret']),
            lambda p: p['aircraft'][0].update(updated_at=time.time() + 1000),
            lambda p: p['airports'][0].update(icao='KJFK'),
            lambda p: p['flights'][0]['metadata'].update(origin="DCA';DROP"),
        ]
        for mutate in mutations:
            payload = copy.deepcopy(self.exported())
            mutate(payload)
            with self.assertRaises(ValueError):
                records.import_records(self.target, payload, self.wanted, max_flight_seconds=3000)
            self.assertIsNone(self.target.get_flight('RPA4570'))
            self.assertIsNone(self.target.get_aircraft('A4E8EF'))

    def test_unverified_aircraft_not_exported_and_iata_alias_keeps_icao_key(self):
        self.source._connection.execute('UPDATE aircraft_metadata SET verified=0')
        self.assertEqual(self.exported()['aircraft'], [])
        wanted = records.query(airports=['DCA'])
        response = records.export_records(self.source._connection, wanted, self.origin)
        records.import_records(self.target, response, wanted, max_flight_seconds=3000)
        self.assertEqual(self.target.get_airport('KDCA'), 'DCA')
        self.assertIsNone(self.target.get_airport('DCA'))


class NetworkTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.origin = CacheDatabase(str(Path(self.directory.name) / 'origin.db'), None, None)
        self.target = CacheDatabase(str(Path(self.directory.name) / 'target.db'), None, None)
        self.stack.callback(self.origin.close)
        self.stack.callback(self.target.close)
        self.origin.put_flight('RPA4570', FlightMetadata('AAL', 'DCA', 'BOS', marketed_ident='AAL4570'), time.time() + 500)
        self.origin.put_aircraft('A4E8EF', 'E175', 'N415YX')
        self.origin.put_airport('KDCA', 'DCA', 'Washington National')
        self.supplier = PeerCache(config(Path(self.directory.name) / 'origin.db', peer_host='127.0.0.1', peer_port=unused_port()))
        self.stack.callback(self.supplier.close)
        self.supplier.start(self.origin)
        self.address = f'127.0.0.1:{self.supplier._server.server_port}'
        self.client_config = config(Path(self.directory.name) / 'target.db', peer_host='127.0.0.1',
                                    peer_port=unused_port(), peer_addresses=[self.address])
        self.client = PeerCache(self.client_config)
        self.stack.callback(self.client.close)
        self.client.start(self.target)

    def test_two_nodes_share_all_kinds_and_resolver_skips_paid_calls(self):
        for resolver_type in (MarketingCarrierResolver, SelectedFlightResolver):
            with self.subTest(resolver=resolver_type.__name__):
                with patch('feederboard.core.providers.urlopen') as api:
                    resolver = resolver_type(cache_database_path=self.client_config.cache_database_file,
                                              flightradar_api_key='unused', peer_cache=self.client,
                                              legacy_metadata_path=None, legacy_airport_path=None)
                    try:
                        result = resolver.resolve('RPA4570', 'RPA', 'A4E8EF')
                        self.assertEqual(result.marketing_icao, 'AAL')
                        self.assertEqual(resolver.with_aircraft_cache('A4E8EF', result).registration, 'N415YX')
                    finally:
                        resolver.close()
                    api.assert_not_called()
        self.assertEqual(self.target.get_airport_metadata('KDCA'), ('DCA', 'Washington National'))
        self.assertEqual(self.client.snapshot()['imports'], 3)

    def test_wrong_token_cannot_read_or_import_data(self):
        self.client.auth = Authentication('another-secret-with-enough-characters')
        self.assertEqual(self.client.lookup(self.target, callsign='RPA4570'), 0)
        self.assertIsNone(self.target.get_flight('RPA4570'))
        self.assertGreater(self.supplier.snapshot()['rejected'], 0)

    def test_unknown_tampered_and_replayed_requests_rejected(self):
        body = encode(dict(version=1, node=self.client.node, query=records.query('RPA4570')))
        headers = self.client.auth.sign('request', body)
        def send(data, supplied):
            return urlopen(Request('http://' + self.address + PATH, data=data, headers=supplied), timeout=2)
        with send(body, headers) as response:
            self.assertEqual(response.status, 200)
        for data, supplied in ((body, headers), (body + b' ', self.client.auth.sign('request', body)), (body, {})):
            with self.assertRaises(HTTPError) as raised:
                send(data, supplied)
            self.assertEqual(raised.exception.code, 403)

    def test_selected_resolver_queries_peers_before_its_explicit_provider_refresh(self):
        resolver = SelectedFlightResolver(cache_database_path=self.client_config.cache_database_file,
                                          flightradar_api_key='unused', peer_cache=self.client,
                                          legacy_metadata_path=None, legacy_airport_path=None)
        try:
            with patch('feederboard.core.providers.urlopen') as api:
                self.assertEqual(resolver.resolve('RPA4570', 'RPA', 'A4E8EF').marketed_ident, 'AAL4570')
                self.assertTrue(resolver.last_lookup_success)
                api.assert_not_called()
        finally:
            resolver.close()

    def test_session_tap_imports_peer_route_without_available_fr24(self):
        from feederboard.core.models import Aircraft, utcnow
        from feederboard.core.runtime import FlightTrackingSession

        for enabled, key in ((True, ''), (False, 'unused')):
            cfg = config(Path(self.directory.name) / f'touch-{enabled}.db',
                         peer_host='127.0.0.1', peer_port=unused_port(),
                         peer_addresses=[self.address], flightradar_enabled=enabled,
                         flightradar_api_key=key)
            with self.subTest(fr24_enabled=enabled), \
                 patch('feederboard.core.runtime.receive_forever'), \
                 patch('feederboard.core.providers.urlopen') as api, \
                 patch('feederboard.core.credit_usage.urlopen') as credits, \
                 FlightTrackingSession(cfg) as session:
                aircraft = Aircraft('A4E8EF', utcnow(), callsign='RPA4570', latitude=39, longitude=-77)
                session.tracker.update(aircraft)
                self.assertIsNone(session.metadata(aircraft).destination)
                self.assertTrue(session.refresh_selected(aircraft.hex_id))
                deadline = time.monotonic() + 3
                while session._selected_loader.has_pending() and time.monotonic() < deadline:
                    time.sleep(.01)
                self.assertTrue(session.poll())
                result = session.metadata(aircraft)
                self.assertEqual((result.origin, result.destination, result.registration), ('DCA', 'BOS', 'N415YX'))
                self.assertFalse(session.refresh_selected(aircraft.hex_id))
                api.assert_not_called()
                credits.assert_not_called()

    def test_airport_lookup_uses_peer_before_airport_api(self):
        from feederboard.core.providers import AirportCodeResolver
        self.origin.put_airport('ZZZZ', 'ZZZ', 'Unlisted Airport')
        with patch('feederboard.core.providers.urlopen') as api:
            airport = AirportCodeResolver('unused', self.target, peer_cache=self.client)
            self.assertEqual(airport.resolve('ZZZZ'), 'ZZZ')
            self.assertEqual(self.target.get_airport_metadata('ZZZZ'), ('ZZZ', 'Unlisted Airport'))
            api.assert_not_called()

    def test_expired_peer_flight_does_not_prevent_aircraft_import(self):
        self.origin._connection.execute('UPDATE flight_metadata SET expires_at=?', (time.time() - 1,))
        self.origin._connection.commit()
        changed = self.client.lookup(self.target, callsign='RPA4570', icao='A4E8EF')
        self.assertEqual(changed, 1)
        self.assertIsNone(self.target.get_flight('RPA4570'))
        self.assertEqual(self.target.get_aircraft('A4E8EF'), ('E175', 'N415YX'))

    def test_peer_import_works_without_provider_keys(self):
        resolver = MarketingCarrierResolver(cache_database_path=self.client_config.cache_database_file,
                                              peer_cache=self.client, legacy_metadata_path=None, legacy_airport_path=None)
        try:
            with patch('feederboard.core.providers.urlopen') as api:
                self.assertEqual(resolver.resolve('RPA4570', 'RPA', 'A4E8EF').destination, 'BOS')
                api.assert_not_called()
        finally:
            resolver.close()

    def test_bad_response_signature_is_not_imported(self):
        with patch.object(self.supplier.auth, 'sign', wraps=self.supplier.auth.sign) as signing:
            signing.side_effect = lambda *args, **kwargs: {'X-Feederboard-Nonce': '0' * 32,
                'X-Feederboard-Time': str(int(time.time())), 'X-Feederboard-Signature': '0' * 64}
            self.assertEqual(self.client.lookup(self.target, callsign='RPA4570'), 0)
        self.assertIsNone(self.target.get_flight('RPA4570'))

    def test_unavailable_peer_falls_back_to_paid_provider_and_paused_client_does_nothing(self):
        self.client.config = replace(self.client_config, peer_addresses=[f'127.0.0.1:{unused_port()}'])
        resolver = MarketingCarrierResolver(cache_database_path=self.client_config.cache_database_file,
                                          flightradar_api_key='unused', peer_cache=self.client,
                                          legacy_metadata_path=None, legacy_airport_path=None)
        try:
            with patch.object(resolver._providers, 'flightradar', return_value=FlightMetadata('AAL', 'DCA', 'BOS')) as api:
                self.assertEqual(resolver.resolve('RPA4570', 'RPA', 'A4E8EF').origin, 'DCA')
                api.assert_called_once()
        finally:
            resolver.close()
        self.client.allowed = lambda: False
        with patch.object(self.client, '_fetch') as fetching:
            self.assertEqual(self.client.lookup(self.target, callsign='RPA123'), 0)
            fetching.assert_not_called()

    def test_paused_and_outside_hours_sessions_serve_queries_and_bulk_sync_without_gathering(self):
        from feederboard.core.runtime import FlightTrackingSession
        from feederboard.core.models import Aircraft, utcnow
        from feederboard.core.sync import sync_peer
        for outside_hours in (False, True):
            cfg = config(self.supplier.config.cache_database_file, peer_host='127.0.0.1',
                         peer_port=unused_port(), screen_enabled=False,
                         gathering_enabled=outside_hours, schedule_enabled=outside_hours,
                         flightradar_api_key='unused-key', flightaware_api_key='unused-key')
            with self.subTest(outside_hours=outside_hours), \
                 patch('feederboard.core.control.scheduled_on', return_value=not outside_hours), \
                 patch('feederboard.core.runtime.receive_forever') as receiver, \
                 patch('feederboard.core.providers.urlopen') as provider, \
                 patch('feederboard.core.credit_usage.urlopen') as credits, \
                 patch('feederboard.core.flightaware_usage.urlopen') as spending:
                with FlightTrackingSession(cfg) as session:
                    peer = session._peer_cache
                    self.assertFalse(session.gathering)
                    self.assertFalse(session.requests_allowed())
                    self.assertTrue(peer.can_serve())
                    address = f'127.0.0.1:{peer._server.server_port}'
                    self.client.config = replace(self.client_config, peer_addresses=[address])
                    self.client.lookup(self.target, callsign='RPA4570', icao='A4E8EF', airports=['KDCA'])
                    self.assertEqual(self.target.get_flight('RPA4570').marketed_ident, 'AAL4570')
                    self.assertEqual(self.target.get_aircraft('A4E8EF'), ('E175', 'N415YX'))
                    self.assertEqual(self.target.get_airport('KDCA'), 'DCA')
                    self.assertEqual(sync_peer(self.client, self.target, address)['status'], 'complete')
                    session.enrich([Aircraft('A4E8EF', utcnow(), callsign='RPA4570')])
                    self.assertFalse(session.loader.has_pending())
                    with patch.object(peer, '_fetch') as outbound:
                        self.assertEqual(peer.lookup(session.resolver._database, callsign='RPA123'), 0)
                        outbound.assert_not_called()
                    # A pending gathering transition does not revoke serving;
                    # the front end will restart the transport session normally.
                    session.control.set_overrides({'gathering': True})
                    self.assertTrue(peer.can_serve())
                    self.assertTrue(session.needs_restart())
                self.assertFalse(peer.snapshot()['listening'])
                receiver.assert_not_called()
                provider.assert_not_called()
                credits.assert_not_called()
                spending.assert_not_called()

    def test_serving_is_revoked_on_shutdown_and_configuration_revision(self):
        from feederboard.core.runtime import FlightTrackingSession
        cfg = config(self.supplier.config.cache_database_file, gathering_enabled=False,
                     peer_host='127.0.0.1', peer_port=unused_port(),
                     config=str(Path(self.directory.name) / 'paused.yaml'))
        with FlightTrackingSession(cfg) as session:
            peer = session._peer_cache
            self.assertTrue(peer.can_serve())
            session.shutdown.set()
            self.assertFalse(peer.can_serve())
            session.shutdown.clear()
            session.control.update_config({'peer_enabled': False}, 0)
            self.assertFalse(peer.can_serve())
        self.assertFalse(peer.snapshot()['listening'])

    def test_cache_server_does_not_make_provider_calls(self):
        with patch('feederboard.core.providers.urlopen') as api:
            self.client.lookup(self.target, callsign='ZZZ999', icao='000001')
            api.assert_not_called()
        self.assertEqual(self.origin._connection.execute('SELECT COUNT(*) FROM api_usage').fetchone()[0], 0)


class DiscoveryAndLifecycleTests(unittest.TestCase):
    def test_api_endpoint_advertisement(self):
        for enabled, host, expected in (
            (True, '0.0.0.0', {'web_port': '9123'}),
            (True, '192.168.1.25', {'web_host': '192.168.1.25', 'web_port': '9123'}),
            (False, '0.0.0.0', {}),
            (True, '127.0.0.1', {}),
            (True, '127.0.0.2', {}),
            (True, 'localhost', {}),
        ):
            with self.subTest(enabled=enabled, host=host):
                cfg = config('unused.db', web_enabled=enabled, web_host=host, web_port=9123, web_token='test-web-token')
                self.assertEqual(discovery_properties(cfg, 'node-id'),
                                 {'version': '1', 'node': 'node-id', **expected})

    def test_discovery_registers_no_secrets_and_validates_candidates(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from feederboard.core.peer_cache import SERVICE
        from feederboard.core.runtime import FlightTrackingSession
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'cache.db'
            db = CacheDatabase(str(path), None, None)
            self.addCleanup(db.close)
            peer = PeerCache(config(path, peer_host='127.0.0.1', peer_port=unused_port(),
                                    web_enabled=True, web_host='192.168.1.25', web_port=9123, web_token='test-web-token'))
            self.addCleanup(peer.close)
            peer.start(db)
            with patch('zeroconf.Zeroconf') as zc_factory, patch('zeroconf.ServiceBrowser') as browsing:
                zc = zc_factory.return_value
                peer._start_discovery()
                info = zc.register_service.call_args.args[0]
                self.assertNotIn(TOKEN.encode(), repr(info.properties).encode())
                self.assertEqual(info.type, SERVICE)
                self.assertEqual(info.port, peer._server.server_port)
                self.assertEqual(info.properties[b'web_host'], b'192.168.1.25')
                self.assertEqual(info.properties[b'web_port'], b'9123')
                listener = browsing.call_args.args[2]
                zc.get_service_info.return_value = SimpleNamespace(
                    properties={b'version': b'1', b'node': b'f' * 32}, port=8787,
                    parsed_addresses=lambda *_: ['192.168.1.10', '8.8.8.8'])
                listener.add_service(zc, SERVICE, 'board')
                with peer._lock:
                    self.assertIn('192.168.1.10:8787', peer._addresses_locked())
                    self.assertNotIn('8.8.8.8:8787', peer._addresses_locked())
                listener.remove_service(zc, SERVICE, 'board')
                self.assertEqual(peer.snapshot()['peers'], 0)
                peer.close()
                zc.close.assert_called_once()
                browsing.return_value.cancel.assert_called_once()

    def test_session_serves_while_paused_but_not_during_replay(self):
        from feederboard.core.runtime import FlightTrackingSession
        with TemporaryDirectory() as folder:
            for active, replay in ((True, ''), (False, ''), (True, str(Path(folder) / 'missing.sbs'))):
                cfg = config(Path(folder) / 'cache.db', gathering_enabled=active, replay=replay,
                             flightradar_enabled=False, flightaware_enabled=False)
                with self.subTest(active=active, replay=bool(replay)), \
                     patch('feederboard.core.runtime.PeerCache') as factory, \
                     patch('feederboard.core.runtime.receive_forever'), \
                     patch('feederboard.core.runtime.replay_forever'):
                    with FlightTrackingSession(cfg) as session:
                        if not replay:
                            factory.return_value.start.assert_called_once()
                            with patch.object(session._peer_cache, 'lookup') as lookup:
                                session.metadata(type('Aircraft', (), {'callsign': 'RPA4570', 'hex_id': 'A4E8EF'})())
                                lookup.assert_not_called()
                        else:
                            factory.assert_not_called()
                    if not replay:
                        factory.return_value.close.assert_called_once()

    def test_peer_token_survives_comment_preserving_save_without_public_exposure(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'config.yaml'
            path.write_text('# private group\npeer_token: "' + TOKEN + '"  # Keep private\n')
            control = ControlState(config(Path(folder) / 'cache.db', config=str(path)))
            control.update_config({'brightness': 42}, 0)
            self.assertIn('# Keep private', path.read_text())
            self.assertEqual(load_config(str(path))['peer_token'], TOKEN)
            self.assertNotIn(TOKEN, json.dumps(control.snapshot()))
