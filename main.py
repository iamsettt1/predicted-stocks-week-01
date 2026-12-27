"""Sandbox entrypoint for predicted-stocks-week-01.

The grader runs this file offline. Its only job is to copy the bind
receipt (PREDICTED.json) from the bot directory to the output directory,
byte for byte. The live trading bot lives in python/main.py and runs on
the entrant's own machine; nothing here trades or touches the network.
"""

import os
import shutil
import sys


def locate():
    """Return (source, destination) for the PREDICTED.json copy.

    In the sandbox the paths are /bot/PREDICTED.json and
    /output/PREDICTED.json. Locally (for a smoke test) fall back to the
    PREDICTED.json sitting next to this file and an ./output folder.
    BOT_DIR / OUTPUT_DIR override both, which keeps the local test from
    ever writing outside the checkout.
    """
    here = os.path.dirname(os.path.abspath(__file__))
    bot_dir = os.environ.get("BOT_DIR") or ("/bot" if os.path.isdir("/bot") else here)
    out_dir = os.environ.get("OUTPUT_DIR") or (
        "/output" if os.path.isdir("/bot") else os.path.join(here, "output")
    )
    return os.path.join(bot_dir, "PREDICTED.json"), os.path.join(out_dir, "PREDICTED.json")


def main():
    src, dst = locate()
    if not os.path.isfile(src):
        print(f"missing bind receipt: {src}", file=sys.stderr)
        return 1
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    # copyfile keeps the bytes identical, which the double-run check wants;
    # refuse an empty receipt rather than copying a placeholder through.
    if os.path.getsize(src) == 0:
        print(f"bind receipt is empty: {src}", file=sys.stderr)
        return 1
    shutil.copyfile(src, dst)
    print(f"copied {src} -> {dst} ({os.path.getsize(dst)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
