# Bundled data assets

`airport_codes.json` is an offline ICAO-to-IATA/name reference derived from
[OurAirports data](https://ourairports.com/data/), which is public domain.
It includes airports with a four-letter ICAO and three-letter IATA code, plus
medium/large airports without an IATA code; closed airports are excluded.
The source CSV URL and SHA-256 checksum are embedded in the JSON. It supplies
recognizable labels and names without runtime network requests.

To refresh the reference, download the upstream `airports.csv` and run
`python3 scripts/build_airport_reference.py /path/to/airports.csv`, saving its
JSON output as `feederboard/assets/airport_codes.json`. Review the data diff
before replacing the bundled reference.

`ne_50m_coastline.geojson` is the 1:50m coastline dataset from
[Natural Earth](https://www.naturalearthdata.com/downloads/50m-physical-vectors/50m-coastline/).
Natural Earth data is in the public domain. The file is used locally to draw
the overview map and does not cause any runtime network requests.

`ne_50m_admin_1_states_provinces_lines.geojson` comes from Natural Earth's
[1:50m states and provinces lines](https://www.naturalearthdata.com/downloads/50m-cultural-vectors/50m-admin-1-states-provinces/).
It has been filtered to US features and is used to draw state boundaries.
