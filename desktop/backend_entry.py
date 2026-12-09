"""PyInstaller entry point for the frozen `secretary-backend` sidecar (same CLI as `python -m secretary`)."""
from secretary.__main__ import main

if __name__ == "__main__":
    raise SystemExit(main())
