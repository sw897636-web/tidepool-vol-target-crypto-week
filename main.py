"""Sandbox entrypoint for predicted-crypto-week-02 (program/v1, Python 3.13).

Copies PREDICTED.json from the repository root (/bot) to
/output/PREDICTED.json (MAKEFUN_OUTPUT_DIR overrides the output directory).
The live bot (bot.py) runs on the entrant's own infrastructure; this
sandbox has no network and env_secrets: false, and nothing else it writes
is scored. Output is byte-identical across runs.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def main() -> int:
    bot_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    output_dir.mkdir(parents=True, exist_ok=True)
    source = bot_dir / "PREDICTED.json"
    destination = output_dir / "PREDICTED.json"
    try:
        shutil.copyfile(source, destination)
    except OSError as exc:
        print("PREDICTED.json could not be copied from " + str(bot_dir) + ": " + str(exc),
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
