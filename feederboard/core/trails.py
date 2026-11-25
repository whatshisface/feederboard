"""Bounded cached flight-trail deltas; callers own synchronization."""
from collections import OrderedDict
import math
import secrets


class TrailDeltas:
    def __init__(self, history_limit=128):
        self.current = {}
        self.history = OrderedDict()
        self.history_limit = history_limit

    def publish(self, trails):
        self.current = {
            key.upper(): tuple((lat, lon) for lat, lon in points[-64:]
                               if math.isfinite(lat) and math.isfinite(lon)
                               and -90 <= lat <= 90 and -180 <= lon <= 180)
            for key, points in trails.items()
        }

    def delta(self, hex_id, cursor=None):
        points = self.current[hex_id]
        previous = self.history.get(cursor)
        if previous is not None and previous[0] == hex_id:
            old = previous[1]
            self.history.move_to_end(cursor)
            if old == points:
                return dict(cursor=cursor, reset=False, remove_prefix=0,
                            remove_suffix=0, points=[])
            # Find the longest old contiguous segment matching the new prefix.
            # The transient latest position may be replaced before sampling.
            start, length = 0, 0
            for index in range(len(old)):
                count = 0
                while (index + count < len(old) and count < len(points)
                       and old[index + count] == points[count]):
                    count += 1
                if count > length:
                    start, length = index, count
            reset = not length
            remove_prefix = start if length else 0
            remove_suffix = len(old) - start - length if length else 0
            appended = points[length:] if length else points
        else:
            reset, remove_prefix, remove_suffix, appended = True, 0, 0, points
        token = secrets.token_hex(16)
        self.history[token] = (hex_id, points)
        while len(self.history) > self.history_limit:
            self.history.popitem(last=False)
        return dict(cursor=token, reset=reset, remove_prefix=remove_prefix,
                    remove_suffix=remove_suffix, points=list(appended))
