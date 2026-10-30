"""Compatibility entry point for shared metadata backfill."""
from .core.backfill import main

if __name__ == "__main__":
    raise SystemExit(main())
