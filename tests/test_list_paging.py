"""List pages stay populated as eligible aircraft change between frames."""
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import Mock, patch

from feederboard.led.app import _run_session, ranked_list_rows
from feederboard.core.config import AppConfig
from feederboard.core.control import ControlState
from feederboard.core.models import Aircraft, FlightMetadata, utcnow
from feederboard.led.scenes import FlightListSnapshot
from feederboard.core.selection import FilteredTracker
from feederboard.core.tracker import AircraftTracker
from test_features import CaptureDisplay


def flights(count, now=None):
    now = now or utcnow()
    return tuple((Aircraft(f'ABC{index:03}', now, callsign=f'AAL{index + 1}',
                           latitude=(index + 1) / 100, longitude=0, on_ground=False),
                  float(index), FlightMetadata('AAL')) for index in range(count))


class ListPagingTests(unittest.TestCase):
    def test_cached_registration_outranks_hex_but_never_overrides_priority(self):
        nearby = [(Aircraft(f'ABC00{i}', utcnow(), callsign=call), i)
                  for i, call in enumerate([None, None, 'N1DS', None, 'AAL123'])]
        def metadata(aircraft):
            return FlightMetadata('', registration='N123AB' if aircraft.hex_id == 'ABC003' else None)
        for limit in (3, 5):
            rows = ranked_list_rows(nearby, metadata, limit, {'ABC000': 'friend'})
            self.assertEqual([a.hex_id for a, _, _ in rows],
                             ['ABC000', 'ABC002', 'ABC003', 'ABC004', 'ABC001'][:limit])

    def test_every_page_is_full_and_all_flights_are_shown_without_duplicates_within_a_page(self):
        for count in range(26):
            with self.subTest(count=count):
                snapshot = FlightListSnapshot(flights(count), 100, 4)
                seen = set()
                for index in range(snapshot.page_count()):
                    rows = snapshot.page(100 + index * 4)
                    ids = [a.hex_id for a, _, _ in rows]
                    self.assertEqual(len(ids), min(count, 5))
                    self.assertEqual(len(ids), len(set(ids)))
                    seen.update(ids)
                self.assertEqual(seen, {a.hex_id for a, _, _ in snapshot.flights})

    def test_prefetch_matches_the_actual_current_and_next_overlapping_pages(self):
        for count in range(1, 26):
            snapshot = FlightListSnapshot(flights(count), 100, 4)
            for index in range(snapshot.page_count()):
                now = 100 + index * 4
                with self.subTest(flights=count, page=index + 1):
                    expected = dict.fromkeys(a.hex_id for a, _, _ in snapshot.page(now) + snapshot.page(now + 4))
                    actual = [snapshot.flights[i][0].hex_id for i in snapshot.prefetch_indices(now)]
                    self.assertEqual(actual, list(expected))

    def test_expired_positions_compact_before_paging_even_without_refresh(self):
        now = utcnow()
        saved = flights(10, now)
        tracker = AircraftTracker()
        for aircraft, _, _ in saved:
            tracker.update(aircraft)
        snapshot = FlightListSnapshot(saved, 100, 4)
        later = now + timedelta(seconds=61)
        with patch('feederboard.core.tracker.utcnow', return_value=later):
            for aircraft, _, _ in saved[:5]:
                tracker.update(Aircraft(aircraft.hex_id, later, latitude=aircraft.latitude, longitude=0))
            # The entire originally selected second page has lost its position.
            rows = snapshot.live_page(104, tracker, 0, 0, {})
            self.assertEqual([a.hex_id for a, _, _ in rows], [a.hex_id for a, _, _ in saved[:5]])

    def test_refresh_backfills_filtered_flights_without_reordering_survivors(self):
        saved = flights(12)
        tracker = AircraftTracker()
        for aircraft, _, _ in saved:
            tracker.update(aircraft)
        selected = FilteredTracker(tracker, AppConfig(airborne_only=True))
        snapshot = FlightListSnapshot(saved[:10], 100, 4)
        tracker.update(Aircraft('ABC001', utcnow(), on_ground=True))
        tracker.update(Aircraft('ABC003', utcnow(), on_ground=True))
        # An existing flight moving closer must not rearrange surviving rows.
        tracker.update(Aircraft('ABC009', utcnow(), latitude=.001, longitude=0))
        refreshed = snapshot.refresh(selected, 0, 0, 10)
        expected = [a.hex_id for a, _, _ in saved if a.hex_id not in {'ABC001', 'ABC003'}]
        self.assertEqual([a.hex_id for a, _, _ in refreshed.flights], expected)
        self.assertEqual(refreshed.started_at, snapshot.started_at)
        self.assertEqual(refreshed.page_seconds, 4)
        for now in (100, 104):
            self.assertEqual(len(refreshed.live_page(now, selected, 0, 0, {})), 5)
        self.assertIs(refreshed.refresh(selected, 0, 0, 10), refreshed)

    def test_live_page_count_changes_preserve_phase_deadline_and_allow_new_arrivals(self):
        saved = flights(12)
        tracker = AircraftTracker()
        for aircraft, _, _ in saved[:4]:
            tracker.update(aircraft)
        snapshot = FlightListSnapshot(saved, 100, 4)
        refreshed = snapshot.refresh(tracker, 0, 0, 20)
        self.assertEqual(refreshed.page_count(), 1)
        self.assertEqual(refreshed.page_seconds, 12)
        self.assertIsNone(refreshed.next_page_at(111))
        self.assertEqual(len(refreshed.live_page(111, tracker, 0, 0, {})), 4)
        for aircraft, _, _ in saved[4:]:
            tracker.update(aircraft)
        restored = refreshed.refresh(tracker, 0, 0, 10)
        self.assertEqual(len(restored.flights), 10)
        self.assertEqual(restored.page_count(), 2)
        self.assertEqual(restored.page_seconds * restored.page_count(), 12)
        empty = FlightListSnapshot((), 100, 12).refresh(tracker, 0, 0, 10)
        self.assertEqual(len(empty.page(111)), 5)
        self.assertEqual(empty.page_seconds * empty.page_count(), 12)

    def test_refresh_does_not_transfer_metadata_when_an_aircraft_changes_callsign(self):
        saved = flights(6)
        tracker = AircraftTracker()
        for aircraft, _, _ in saved:
            tracker.update(aircraft)
        snapshot = FlightListSnapshot(saved[:5], 100, 4)
        tracker.update(Aircraft('ABC000', utcnow(), callsign='DAL99'))
        rows = snapshot.refresh(tracker, 0, 0, 10).live_page(100, tracker, 0, 0, {})
        self.assertEqual(rows[0][2], FlightMetadata('DAL'))

    def test_runtime_reconciles_before_render_without_network(self):
        with TemporaryDirectory() as folder:
            config = AppConfig(scene='list', gathering_enabled=False, airborne_only=True, latitude=0, longitude=0,
                               list_page_count=1, cache_database_file=str(Path(folder) / 'cache.db'),
                               status_file='')
            tracker = AircraftTracker()
            for aircraft, _, _ in flights(6):
                tracker.update(aircraft)
            control, display, shutdown = ControlState(config), CaptureDisplay(), threading.Event()
            worker = Mock()
            worker.snapshot.return_value = {'last_error': None, 'alive': False}
            worker.drain.return_value = False
            rendered = []
            def render(rows, *, highlights=None):
                rendered.append([a.hex_id for a, _, _ in rows])
                if len(rendered) == 1:
                    tracker.update(Aircraft('ABC001', utcnow(), on_ground=True))
                else:
                    shutdown.set()
            display.render_flight_list = render
            timer = threading.Timer(3, shutdown.set)
            timer.start()
            try:
                with patch('feederboard.core.runtime.AircraftTracker', return_value=tracker), \
                     patch('feederboard.core.runtime.MetadataLoader', return_value=worker), \
                     patch('feederboard.core.providers.urlopen') as network:
                    self.assertEqual(_run_session(config, control, 0, shutdown, display), 0)
                    network.assert_not_called()
            finally:
                timer.cancel()
            self.assertEqual(rendered, [
                ['ABC000', 'ABC001', 'ABC002', 'ABC003', 'ABC004'],
                ['ABC000', 'ABC002', 'ABC003', 'ABC004', 'ABC005'],
            ])
            worker.submit.assert_not_called()

    def test_runtime_prefetch_uses_reconciled_rows(self):
        with TemporaryDirectory() as folder:
            config = AppConfig(scene='list', once=True, list_api_lookups=True,
                               airborne_only=True, latitude=0, longitude=0, list_page_count=1,
                               cache_database_file=str(Path(folder) / 'cache.db'), status_file='')
            tracker = AircraftTracker()
            for aircraft, _, _ in flights(6):
                tracker.update(aircraft)
            worker = Mock()
            worker.snapshot.return_value = {'last_error': None, 'alive': False}
            worker.drain.return_value = False
            def snapshot_rows(*args, **kwargs):
                rows = ranked_list_rows(*args, **kwargs)
                tracker.update(Aircraft('ABC001', utcnow(), on_ground=True))
                return rows
            with patch('feederboard.core.runtime.AircraftTracker', return_value=tracker), \
                 patch('feederboard.core.runtime.MetadataLoader', return_value=worker), \
                 patch('feederboard.core.runtime.receive_forever'), \
                 patch('feederboard.led.app.ranked_list_rows', side_effect=snapshot_rows), \
                 patch('feederboard.core.providers.urlopen') as network:
                self.assertEqual(_run_session(config, ControlState(config), 0, threading.Event(), CaptureDisplay()), 0)
                network.assert_not_called()
            self.assertEqual([call.args[2] for call in worker.submit.call_args_list],
                             ['ABC000', 'ABC002', 'ABC003', 'ABC004', 'ABC005'])
