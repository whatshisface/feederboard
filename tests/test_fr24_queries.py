from contextlib import closing
from io import StringIO
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from feederboard.core.marketing import MarketingCarrierResolver
from feederboard.core.models import FlightMetadata
from feederboard.core.providers import FlightProviders


class FlightQueryTests(unittest.TestCase):
    def provider(self, *responses):
        transport = Mock()
        transport.get.side_effect = responses
        return FlightProviders('test', None, None, transport), transport

    def queries(self, transport):
        return [parse_qs(urlsplit(call.args[0].full_url).query) for call in transport.get.call_args_list]

    def test_matching_first_result_uses_registration_and_one_request(self):
        provider, transport = self.provider({'data': [{'hex': 'abc123', 'type': 'A319'}]})
        self.assertEqual(provider.flightradar('AAL123', 'AAL', 'ABC123', ' n123aa ').aircraft_type, 'A319')
        query, = self.queries(transport)
        self.assertEqual(query['limit'], ['1'])
        self.assertEqual(query['registrations'], ['N123AA'])
        self.assertEqual(query['callsigns'], ['AAL123'])

    def test_mismatch_missing_hex_empty_and_ended_expand_once(self):
        for first in ([{'hex': 'DEF456'}], [{}], [], [{'hex': 'ABC123', 'flight_ended': True}]):
            with self.subTest(first=first):
                provider, transport = self.provider({'data': first}, {'data': [
                    {'hex': 'DEF456', 'type': 'WRONG'}, {'hex': 'ABC123', 'type': 'A319'}]})
                result = provider.flightradar('AAL123', 'AAL', 'ABC123', 'N123AA')
                self.assertEqual(result.aircraft_type, 'A319')
                queries = self.queries(transport)
                self.assertEqual([q['limit'] for q in queries], [['1'], ['10']])
                self.assertEqual(queries[0]['registrations'], queries[1]['registrations'])
                self.assertEqual(queries[0]['flight_datetime_from'], queries[1]['flight_datetime_from'])

    def test_query_stops_without_a_match(self):
        cases = (
            ('no match after expansion', 'ABC123', ({'data': []}, {'data': [{'hex': 'WRONG'}]}), [['1'], ['10']]),
            ('transport failure', 'ABC123', (None,), [['1']]),
            ('unknown aircraft hex', '', ({'data': []},), [['1']]),
        )
        for case, icao, responses, limits in cases:
            with self.subTest(case=case):
                provider, transport = self.provider(*responses)
                self.assertIsNone(provider.flightradar('AAL123', 'AAL', icao))
                queries = self.queries(transport)
                self.assertEqual([query['limit'] for query in queries], limits)
                self.assertNotIn('registrations', queries[0])

    def test_resolver_uses_aircraft_cache_observation_or_explicit_registration(self):
        cases = [('AAL123', None, 'N123AA'), ('N456BB', None, 'N456BB'),
                 ('AAL123', ' c-fabc ', 'C-FABC')]
        for callsign, supplied, expected in cases:
            with self.subTest(callsign=callsign, supplied=supplied):
                with closing(MarketingCarrierResolver('test', cache_database_path=':memory:',
                             legacy_metadata_path=None, legacy_airport_path=None)) as resolver:
                    resolver.with_aircraft_cache('ABC123', FlightMetadata('AAL'), 'N123AA')
                    response = StringIO('{"data": [{"hex": "ABC123", "type": "A319"}]}')
                    with patch('feederboard.core.providers.urlopen', return_value=response) as network:
                        result = resolver.resolve(callsign, 'AAL', 'ABC123', registration=supplied)
                    self.assertEqual(result.aircraft_type, 'A319')
                    request = network.call_args.args[0]
                    self.assertEqual(parse_qs(urlsplit(request.full_url).query)['registrations'], [expected])
