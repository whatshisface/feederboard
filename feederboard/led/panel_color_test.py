"""Cycle through RGB diagnostics on the physical LED panels."""
from __future__ import annotations

import argparse
import logging
import sys
import time

from ..core.config import AppConfig, build_parser, load_config
from .display import BLACK, WHITE, Matrix, PanelDisplay, RGB


SWATCHES: tuple[tuple[str, RGB, int, int], ...] = (
    ("RED", (255, 0, 0), 0, 42),
    ("BLUE", (0, 0, 255), 42, 84),
    ("GREEN", (0, 255, 0), 84, 128),
)
SCENE_DURATION_SECONDS = 5
FULL_SCREEN_COLORS: tuple[tuple[str, RGB], ...] = (
    ("FULL RED", (255, 0, 0)),
    ("FULL BLUE", (0, 0, 255)),
    ("FULL GREEN", (0, 255, 0)),
    ("FULL WHITE", (255, 255, 255)),
)


def build_color_test_pattern() -> Matrix:
    """Create three labeled swatches, each energizing one RGB channel."""
    pattern = Matrix()
    for label, color, start, end in SWATCHES:
        pattern.rect(start, 0, end - start, pattern.height, color)
        text_width = len(label) * 6 - 1
        text_x = start + ((end - start) - text_width) // 2
        pattern.rect(start, 23, end - start, 17, BLACK)
        pattern.text(text_x, 28, label, WHITE)
    return pattern


def build_solid_pattern(color: RGB) -> Matrix:
    """Fill both panels with one full-intensity color."""
    pattern = Matrix()
    pattern.rect(0, 0, pattern.width, pattern.height, color)
    return pattern


def color_test_scenes() -> tuple[tuple[str, Matrix], ...]:
    """Build the labeled channel scene followed by four solid-color scenes."""
    return (
        ("LABELED RGB", build_color_test_pattern()),
        *((name, build_solid_pattern(color)) for name, color in FULL_SCREEN_COLORS),
    )


def run_color_test(display: PanelDisplay) -> None:
    """Show every diagnostic scene for the configured duration."""
    scenes = color_test_scenes()
    for index, (name, pattern) in enumerate(scenes, start=1):
        print(
            f"Scene {index}/{len(scenes)}: {name} "
            f"({SCENE_DURATION_SECONDS} seconds)",
            flush=True,
        )
        display.render_matrix(pattern)
        time.sleep(SCENE_DURATION_SECONDS)


def main(argv=None) -> None:
    argv = sys.argv[1:] if argv is None else argv
    preliminary = argparse.ArgumentParser(add_help=False)
    preliminary.add_argument('--config', default='feederboard.yaml')
    selected, _ = preliminary.parse_known_args(argv)
    required = any(arg == '--config' or arg.startswith('--config=') for arg in argv)
    parser = build_parser(load_config(selected.config, required=required), selected.config)
    parser.description = 'Cycle physical LED-panel diagnostics using the configured LED driver settings.'
    try:
        config = AppConfig(**vars(parser.parse_args(argv)))
    except (ValueError, argparse.ArgumentTypeError) as error:
        parser.error(str(error))
    logging.basicConfig(level=config.log_level)
    try:
        display = PanelDisplay(config)
    except (RuntimeError, OSError) as error:
        raise SystemExit(f"Unable to initialize panel: {error}") from error

    try:
        run_color_test(display)
    except KeyboardInterrupt:
        pass
    finally:
        display.close()


if __name__ == "__main__":
    main()
