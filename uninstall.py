#!/usr/bin/env python3
"""Remove the dashboard's login item and, optionally, its config.

    python3 uninstall.py           # wizard, asks first
    python3 uninstall.py --now     # no wizard, remove the login item only
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

if "--now" in sys.argv:
    import install
    install.uninstall(purge="--purge" in sys.argv)
    print(install.LOG.text())
else:
    import install
    sys.exit(install.main(["--uninstall"] + [a for a in sys.argv[1:] if a.startswith("--")]))
