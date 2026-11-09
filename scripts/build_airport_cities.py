"""Build city labels matching the bundled airport reference from OurAirports CSV."""
import argparse
import csv
import hashlib
import json
from pathlib import Path


def build_cities(path):
    reference = json.loads((Path(__file__).resolve().parents[1] /
                            'feederboard/core/assets/airport_codes.json').read_text())['airports']
    with path.open(encoding='utf-8', newline='') as stream:
        cities = {row['icao_code']: row['municipality'].strip() for row in csv.DictReader(stream)
                  if row['icao_code'] in reference and row['municipality'].strip()}
    return dict(source='https://raw.githubusercontent.com/davidmegginson/ourairports-data/main/airports.csv',
                license='Public domain', source_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                cities=dict(sorted(cities.items())))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('csv', type=Path)
    print(json.dumps(build_cities(parser.parse_args().csv), ensure_ascii=False, indent=2))
