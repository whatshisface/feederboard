"""Build the offline ICAO-to-IATA reference from a Wikidata SPARQL JSON export."""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re


def build_reference(path):
    source = path.read_bytes()
    designators = defaultdict(set)
    for row in json.loads(source)['results']['bindings']:
        icao, iata = (row[key]['value'] for key in ('icao', 'iata'))
        if re.fullmatch(r'[A-Z]{3}', icao) and re.fullmatch(r'(?![0-9]{2})[A-Z0-9]{2}', iata):
            designators[icao].add(iata)
    airlines = {icao: next(iter(codes)) for icao, codes in designators.items() if len(codes) == 1}
    # BermudAir is missing from the source. NetJets' former 1I was recalled.
    airlines['BMA'] = '2T'
    airlines.pop('EJA', None)
    return dict(source='https://query.wikidata.org/', license='CC0-1.0',
                source_sha256=hashlib.sha256(source).hexdigest(), airlines=dict(sorted(airlines.items())))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('export', type=Path)
    print(json.dumps(build_reference(parser.parse_args().export), indent=2))
