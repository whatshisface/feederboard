"""Touchscreen settings allowlist; validation and persistence stay in core."""
from dataclasses import asdict


GROUPS = (
    dict(id='display', label='Display', fields=[
        dict(key='scene', label='View', type='select', options=[['auto', 'Map and list'], ['map', 'Map'], ['list', 'List'], ['single', 'Map and list']]),
        dict(key='screen_enabled', label='Screen enabled', type='bool'),
        dict(key='screen_map_brightness', label='Map brightness', type='number', min=0, max=100, step=1, unit='%'),
        dict(key='map_details', label='Flight trails and age fading', type='bool'),
    ]),
    dict(id='map', label='Map', fields=[
        dict(key='map_radius_miles', label='Base radius', type='number', min=0, step='any', unit='miles', help='Horizontal half-width before applying zoom.'),
        dict(key='map_zoom_levels', label='Zoom cycle', type='list', help='Comma-separated multipliers, for example 1, 2, 3.'),
        dict(key='trail_points', label='Trail points', type='number', min=0, max=64, step=1),
        dict(key='trail_duration_seconds', label='Trail history', type='number', min=0, step='any', unit='seconds'),
    ]),
    dict(id='timing', label='Timing', fields=[
        dict(key='map_duration_seconds', label='Map duration', type='number', min=0, step='any', unit='seconds', help='Zero skips this view.'),
        dict(key='list_duration_seconds', label='List duration', type='number', min=0, step='any', unit='seconds', help='Zero skips this view.'),
        dict(key='screen_page_seconds', label='Time per list page', type='number', min=1, max=300, step='any', unit='seconds'),
        dict(key='schedule_enabled', label='Use daily schedule', type='bool'),
        dict(key='schedule_start', label='Start time', type='time', help='Local time, 24-hour HH:MM.'),
        dict(key='schedule_end', label='End time', type='time', help='Overnight schedules are supported; equal times mean all day.'),
        dict(key='gathering_enabled', label='Data gathering enabled', type='bool'),
    ]),
    dict(id='location', label='Location', fields=[
        dict(key='screen_location_source', label='Location source', type='select',
             options=[['manual', 'Manual'], ['gps', 'GPS when available']]),
        dict(key='latitude', label='Latitude', type='number', min=-90, max=90, step='any', unit='°'),
        dict(key='longitude', label='Longitude', type='number', min=-180, max=180, step='any', unit='°'),
    ]),
    dict(id='filters', label='Flights', fields=[
        dict(key='airborne_only', label='Airborne aircraft only', type='bool'),
        dict(key='min_altitude_ft', label='Minimum altitude', type='number', step=1, unit='ft', optional=True),
        dict(key='max_altitude_ft', label='Maximum altitude', type='number', step=1, unit='ft', optional=True),
        dict(key='max_distance_nm', label='Maximum distance', type='number', min=0, step='any', unit='NM', optional=True),
        dict(key='position_stale_seconds', label='Position freshness', type='number', min=0, step='any', unit='seconds'),
        dict(key='stale_seconds', label='Aircraft expiry', type='number', min=0, step='any', unit='seconds'),
        dict(key='friends_logo', label='Friends logo', type='text', help='Optional PNG filename beside the board configuration.'),
        dict(key='priority_flights', label='Standing priority flights', type='text', help='Comma-separated callsigns or known flight numbers, for example AAL123, UA456.'),
    ]),
)
SETTING_KEYS = frozenset(field['key'] for group in GROUPS for field in group['fields'])


def settings_snapshot(control, instance):
    config, revision = control.settings()
    values = asdict(config)
    return dict(config={key: values[key] for key in SETTING_KEYS},
                revision=revision, instance=instance, groups=GROUPS)
