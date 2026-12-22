"""Sandbox entrypoint for Calm Tide Momentum (program/v1, Python 3.13).

The make.fun sandbox has no network and no secrets; all it needs from this
repository is the bind-by-receipt file. This program copies PREDICTED.json
from the repository mount to the output directory, byte for byte. The live
trading bot in python/bot.py runs on the entrant's own machine.
"""

import os
import shutil
import sys
from pathlib import Path


def main():
    source_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    output_dir.mkdir(parents=True, exist_ok=True)
    source = source_dir / "PREDICTED.json"
    destination = output_dir / "PREDICTED.json"
    try:
        shutil.copyfile(source, destination)
    except OSError as exc:
        print(f"could not copy PREDICTED.json from {source_dir}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
