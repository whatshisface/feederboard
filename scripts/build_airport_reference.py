"""Print a filtered offline reference from an OurAirports airports.csv download."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import re


def build_reference(path):
    airports = {}
    with path.open(encoding='utf-8', newline='') as stream:
        for row in csv.DictReader(stream):
            code = row.get('icao_code', '').strip().upper()
            iata = row.get('iata_code', '').strip().upper()
            # This heliport uses its local identifier alongside its IATA code.
            if row['ident'] == '6N5':
                code = '6N5'
            if row['type'] == 'closed' or not (code == '6N5' or re.fullmatch(r'[A-Z]{4}', code)):
                continue
            if not re.fullmatch(r'[A-Z]{3}', iata):
                if code != 'KFIT' and row['type'] not in {'large_airport', 'medium_airport'}:
                    continue
                iata = None
            airports[code] = [iata, row['name']]
    return dict(source='https://raw.githubusercontent.com/davidmegginson/ourairports-data/main/airports.csv',
                license='Public domain',
                source_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                airports=dict(sorted(airports.items())))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('csv', type=Path)
    args = parser.parse_args()
    print(json.dumps(build_reference(args.csv), ensure_ascii=False, indent=2))
