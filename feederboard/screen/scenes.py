"""Map/list phase timing, with one zoom step per map visit."""
from dataclasses import dataclass


@dataclass
class ScreenRotation:
    epoch: float | None = None

    def update(self, now, map_seconds, list_seconds, levels, radius, mode='auto'):
        if self.epoch is None:
            self.epoch = now
        elapsed = max(0, now - self.epoch)
        if mode == 'map' and map_seconds > 0:
            return dict(mode='map', visit=0, zoom=levels[0], radius_miles=radius / levels[0])
        if mode == 'list' and list_seconds > 0:
            return dict(mode='list', visit=0)
        total = map_seconds + list_seconds
        if total <= 0:
            return dict(mode='off', visit=0)
        cycle = int(elapsed // total)
        if map_seconds > 0 and elapsed % total < map_seconds:
            zoom = levels[cycle % len(levels)]
            return dict(mode='map', visit=cycle, zoom=zoom, radius_miles=radius / zoom)
        return dict(mode='list', visit=cycle, duration_seconds=list_seconds,
                    elapsed_seconds=elapsed % total - map_seconds)
