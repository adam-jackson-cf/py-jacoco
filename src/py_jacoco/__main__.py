"""Allow running ``python -m py_jacoco``."""

from __future__ import annotations

from py_jacoco.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
