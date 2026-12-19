"""Compatibility entry point; the interface lives in shaderdeck.ui."""
from .ui.application import main

if __name__ == "__main__":
    raise SystemExit(main())
