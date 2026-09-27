"""Display preferences that do not depend on a hardware driver."""
from datetime import datetime


def brightness_at(config, now=None):
    now = now or datetime.now()
    current = now.strftime('%H:%M')
    start, end = config.night_start, config.night_end
    night = start <= current < end if start < end else (current >= start or current < end) if start > end else False
    return config.night_brightness if config.night_enabled and night else config.brightness
