"""Frame Atelier entry point.

``--version`` prints the version without importing Qt or any backend module.
"""

from __future__ import annotations

import sys


def main() -> int:
    if any(arg in ("--version", "-V") for arg in sys.argv[1:]):
        from fa import __version__

        print(__version__)
        return 0
    from fa.app import main as run_app

    run_app()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
