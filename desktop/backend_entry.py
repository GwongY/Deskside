"""PyInstaller entry point for the frozen `secretary-backend` sidecar (same CLI as `python -m secretary`)."""
import sys
import traceback

from secretary.procutil import SCOUT_PARSER


def run() -> int:
    if sys.argv[1:2] == [SCOUT_PARSER]:  # the isolated page parser (pipeline/live_scout.py): no app code but this
        from secretary.pipeline._scout_parser import main as parse

        return parse(sys.argv[1:])
    from secretary.__main__ import main

    return main() or 0


if __name__ == "__main__":
    # An error must end the program: an uncaught one opens a message box in a build without a console, and the
    # program then waits for a click nobody sees.
    try:
        code = run()
    except Exception:  # noqa: BLE001
        if sys.stderr is not None:
            traceback.print_exc()
        code = 1
    raise SystemExit(code)
