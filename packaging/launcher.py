"""Точка входа собранной программы."""

import sys
from pathlib import Path

if len(sys.argv) == 3 and sys.argv[1] == "--selftest":
    from streamix.selftest import run as selftest

    sys.exit(selftest(Path(sys.argv[2])))

from streamix.app import run

sys.exit(run())
