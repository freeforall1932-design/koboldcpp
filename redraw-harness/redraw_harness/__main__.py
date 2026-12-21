"""``python -m redraw_harness`` → same entry point as ``redraw_harness.cli``."""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
