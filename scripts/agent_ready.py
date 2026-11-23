#!/usr/bin/env python3
"""Run the agent-ready CLI from a checkout without installing it."""

import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent_ready.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
