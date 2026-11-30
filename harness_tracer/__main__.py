"""Allow running via `python3 -m harness_tracer`."""

import sys

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
