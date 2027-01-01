# Bundled data assets

[`aircraft_type_labels.json`](aircraft_type_labels.json) maps ICAO aircraft
designators to short model or family labels for the single-flight LED and
terminal views. Use exact keys and up to nine uppercase letters, digits,
spaces or hyphens. Leave familiar codes such as `C172` and `A321` unlisted.
Restart the board to reload edits. No provider calls or cache changes are needed.

Check assignments against the [FAA aircraft designators](https://www.faa.gov/documentLibrary/media/Order/FAA_Order_JO_7360.1K_Aircraft_Type_Designators.pdf)
and [EUROCONTROL aircraft reference](https://www.eurocontrol.int/archive_download/all/node/11352).
Labels describe families where a designator covers several models. For example,
`CRJ9` displays as `CRJ-900` and also covers the CRJ-705.
`C56X` displays as `560XL` because the code alone cannot distinguish an Excel,
XLS or Ascend. Avoid collapsing unrelated Citation models into a single name.

## Aircraft registration and type

Aircraft reference data is provided by [Mictronics](https://github.com/Mictronics/aircraft-database)
under the [Open Data Commons Attribution License](https://opendatacommons.org/licenses/by/1-0/).
The `mictronics-aircraft` submodule supplies the pinned `aircraft_db.zip` export.
The board reads its Mode S address, registration and ICAO type fields locally.
To refresh it, update the submodule pin, rebuild installed packages, and restart
the board. `git submodule update --init --recursive` installs the pinned data.

## Airline list labels

`airline_list_codes.json` is a local IATA-to-display abbreviation table for the
LED flight list and touchscreen flight labels. It replaces less intuitive codes with recognizable two-letter
labels, for example Southwest `WN` → `SW` and JetBlue `B6` → `JB`. Unlisted
airlines retain their IATA code (or ICAO fallback). Values must be two uppercase
letters and unique across the app's known airlines, including unchanged IATA
codes. These are custom display labels, not replacements for official IATA
identities. Changes take effect after restarting the app. No API calls or cache
rewrites are required.

## Airport route labels

[`airport_route_labels.json`](airport_route_labels.json) controls single-flight
route names on the LED and terminal displays. List metro names in
`airport_name_cities` to use airport-specific labels. Use `iata_aliases` for
short names keyed by three-letter IATA code. Use uppercase names with letters,
digits, spaces or hyphens. Configured `airport_overrides` take precedence.
Restart the board to reload edits to the bundled file.

`airport_codes.json` is an offline ICAO-to-IATA/name reference derived from
[OurAirports data](https://ourairports.com/data/), which is public domain.
It includes airports with a four-letter ICAO and three-letter IATA code, plus
medium/large airports without an IATA code. It also includes two verified
Airframes endpoints outside those filters, [East 34th Street Heliport](https://ourairports.com/airports/6N5/)
and [Fitchburg Municipal Airport](https://ourairports.com/airports/KFIT/).
Closed airports are excluded.
The source CSV URL and SHA-256 checksum are embedded in the JSON. It supplies
recognizable labels and names without runtime network requests.

To refresh the reference, download the upstream `airports.csv` and run
`python3 scripts/build_airport_reference.py /path/to/airports.csv`, saving its
JSON output as `feederboard/core/assets/airport_codes.json`. Review the data diff
before replacing the bundled reference.

## Airline designators

`airline_iata_codes.json` is the offline list-mode reference. It pairs [ICAO
designators (P230)](https://www.wikidata.org/wiki/Property:P230) with [IATA
designators (P229)](https://www.wikidata.org/wiki/Property:P229) from Wikidata
under CC0. The bundled export was retrieved December 24, 2026. Wikidata can
retain old assignments. The generator omits ICAO codes with conflicting
IATA values, adds [BermudAir](https://centreforaviation.com/data/profiles/airlines/bermudair-2t),
and excludes [NetJets' recalled designator](https://www.avcodes.co.uk/details.asp?ID=30188).

To refresh, export this query as SPARQL JSON from [Wikidata Query Service](https://query.wikidata.org/).

```sparql
SELECT DISTINCT ?icao ?iata WHERE {
  ?airline wdt:P230 ?icao; wdt:P229 ?iata; p:P230 ?icaoClaim; p:P229 ?iataClaim.
  ?icaoClaim ps:P230 ?icao.
  ?iataClaim ps:P229 ?iata.
  FILTER NOT EXISTS { ?icaoClaim pq:P582 ?end. FILTER(?end <= NOW()) }
  FILTER NOT EXISTS { ?iataClaim pq:P582 ?end. FILTER(?end <= NOW()) }
  FILTER NOT EXISTS { ?airline (wdt:P576|wdt:P3999) ?end. FILTER(?end <= NOW()) }
}
```

Run `python3 scripts/build_airline_reference.py export.json` and save the
output as `feederboard/core/assets/airline_iata_codes.json`. Review changes
to existing pairs because airline designators can be reassigned.

`ne_50m_coastline.geojson` is the 1:50m coastline dataset from
[Natural Earth](https://www.naturalearthdata.com/downloads/50m-physical-vectors/50m-coastline/).
Natural Earth data is in the public domain. The file is used locally to draw
the overview map and does not cause any runtime network requests.

`ne_50m_admin_1_states_provinces_lines.geojson` comes from Natural Earth's
[1:50m states and provinces lines](https://www.naturalearthdata.com/downloads/50m-cultural-vectors/50m-admin-1-states-provinces/).
It has been filtered to US features and is used to draw state boundaries.

`airport_cities.json` adds primary municipality labels and identifies large
airports with scheduled airline service for the bundled ICAO airport keys.
The file records the public-domain OurAirports source URL and CSV SHA-256.
The browser uses the city labels. The LED uses the labels and classifications
to distinguish a city's main airport from smaller airports. ICAO and IATA
lookups use the original airport reference. Refresh with
`python3 scripts/build_airport_cities.py /path/to/airports.csv >
feederboard/core/assets/airport_cities.json`. Review the resulting data diff.
