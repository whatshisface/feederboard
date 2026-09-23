"""Show labeled RGB channel swatches on the physical LED panels."""
from __future__ import annotations

from .display import BLACK, WHITE, Matrix, PanelDisplay, RGB


SWATCHES: tuple[tuple[str, RGB, int, int], ...] = (
    ("RED", (255, 0, 0), 0, 42),
    ("BLUE", (0, 0, 255), 42, 84),
    ("GREEN", (0, 255, 0), 84, 128),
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


def main() -> None:
    try:
        display = PanelDisplay()
    except (RuntimeError, OSError) as error:
        raise SystemExit(f"Unable to initialize panel: {error}") from error

    try:
        display.render_matrix(build_color_test_pattern())
        input(
            "Note the physical color shown in each labeled section, then "
            "press Enter to clear the panels. "
        )
    except KeyboardInterrupt:
        pass
    finally:
        display.close()


if __name__ == "__main__":
    main()
