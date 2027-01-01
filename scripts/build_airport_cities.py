"""Build city labels and airport classifications from the OurAirports CSV."""
import argparse
import csv
import hashlib
import json
from pathlib import Path


def build_cities(path):
    reference = json.loads((Path(__file__).resolve().parents[1] /
                            'feederboard/core/assets/airport_codes.json').read_text())['airports']
    with path.open(encoding='utf-8-sig', newline='') as stream:
        rows = [row for row in csv.DictReader(stream) if row['icao_code'] in reference]
    cities = {row['icao_code']: row['municipality'].strip() for row in rows if row['municipality'].strip()}
    large_scheduled_airports = {row['icao_code'] for row in rows
                               if row['type'] == 'large_airport' and row['scheduled_service'] == 'yes'}
    return dict(source='https://raw.githubusercontent.com/davidmegginson/ourairports-data/main/airports.csv',
                license='Public domain', source_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                cities=dict(sorted(cities.items())), large_scheduled_airports=sorted(large_scheduled_airports))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('csv', type=Path)
    print(json.dumps(build_cities(parser.parse_args().csv), ensure_ascii=False, indent=2))
