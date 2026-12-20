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
    try:
        found = problems(Settings())
    except Exception as exc:  # never echo the message: it can quote a setting's value
        print(f"settings could not be loaded ({type(exc).__name__})", file=sys.stderr)
        return 2
    for line in found:
        print(f"PROBLEM: {line}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
