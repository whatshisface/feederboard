"""Map/list phase timing, with one zoom step per map visit."""
from dataclasses import dataclass, replace


@dataclass
class ScreenRotation:
    epoch: float | None = None
    paused_until: float = 0
    last_update: float | None = None
    manual_mode: bool = False

    def _advance(self, now):
        if self.last_update is not None:
            now = max(now, self.last_update)
        if self.epoch is None:
            self.epoch = now
        if self.last_update is not None:
            self.epoch += max(0, min(now, self.paused_until) - self.last_update)
        self.last_update = now

    def pause(self, now, seconds=60):
        self._advance(now)
        self.paused_until = max(self.paused_until, now + seconds)

    def choose(self, now, target, direction, map_seconds, list_seconds, levels, radius, mode='auto'):
        """Start a manually selected phase; configuration remains unchanged."""
        self._advance(now)
        current = self._scene(now, map_seconds, list_seconds, levels, radius, mode)
        if (target not in {'map', 'list'} or direction not in (-1, 1)
                or (map_seconds if target == 'map' else list_seconds) <= 0):
            return
        cycle = current['visit']
        if target != current['mode']:
            if target == 'map' and direction > 0:
                cycle += 1
            elif target == 'list' and direction < 0:
                cycle -= 1
        cycle %= len(levels)
        self.epoch = now - (cycle * (map_seconds + list_seconds) + (map_seconds if target == 'list' else 0))
        self.pause(now)
        self.manual_mode = True

    def update(self, now, map_seconds, list_seconds, levels, radius, mode='auto'):
        self._advance(now)
        scene = self._scene(now, map_seconds, list_seconds, levels, radius, mode)
        scene['pause_remaining_seconds'] = max(0, self.paused_until - now)
        return scene

    def neighbors(self, now, map_seconds, list_seconds, levels, radius, mode='auto'):
        """Preview both manual destinations without advancing the real rotation."""
        args = (map_seconds, list_seconds, levels, radius, mode)
        current = replace(self)._scene(now, *args)
        target = 'list' if current['mode'] == 'map' else 'map'
        previews = {}
        for name, direction in (('next', 1), ('previous', -1)):
            preview = replace(self)
            preview.choose(now, target, direction, *args)
            previews[name] = preview.update(now, *args)
        return previews

    def _scene(self, now, map_seconds, list_seconds, levels, radius, mode):
        if self.manual_mode and now < self.paused_until:
            mode = 'auto'
        else:
            self.manual_mode = False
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
