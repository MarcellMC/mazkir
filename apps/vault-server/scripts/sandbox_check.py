"""Run the sandbox guard over the settings the environment gives the server.

Used by infra/sandbox/sandbox.sh before it starts anything. Prints the name of
each offending setting, never its value. Exit 1 if there is any.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.config import Settings  # noqa: E402
from src.sandbox_guard import problems  # noqa: E402


def main() -> int:
    found = problems(Settings())
    for line in found:
        print(line)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
