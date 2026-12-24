# Bundled data assets

`airline_list_codes.json` is a local IATA-to-display abbreviation table for the
LED flight list and touchscreen flight labels. It replaces less intuitive codes with recognizable two-letter
labels, for example Southwest `WN` → `SW` and JetBlue `B6` → `JB`. Unlisted
airlines retain their IATA code (or ICAO fallback). Values must be two uppercase
letters and unique across the app's known airlines, including unchanged IATA
codes. These are custom display labels, not replacements for official IATA
identities. Changes take effect after restarting the app. No API calls or cache
rewrites are required.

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

`ne_50m_coastline.geojson` is the 1:50m coastline dataset from
[Natural Earth](https://www.naturalearthdata.com/downloads/50m-physical-vectors/50m-coastline/).
Natural Earth data is in the public domain. The file is used locally to draw
the overview map and does not cause any runtime network requests.

`ne_50m_admin_1_states_provinces_lines.geojson` comes from Natural Earth's
[1:50m states and provinces lines](https://www.naturalearthdata.com/downloads/50m-cultural-vectors/50m-admin-1-states-provinces/).
It has been filtered to US features and is used to draw state boundaries.

`airport_cities.json` adds primary municipality labels for the existing bundled
ICAO airport keys, from the same public-domain OurAirports source. It includes
source URL and CSV SHA-256 and is used for city headings on the full-screen
board. ICAO and IATA lookups use the original airport reference; missing cities
remain unknown rather than being inferred. Refresh independently with
`python3 scripts/build_airport_cities.py /path/to/airports.csv >
feederboard/core/assets/airport_cities.json`. Review the resulting data diff.
