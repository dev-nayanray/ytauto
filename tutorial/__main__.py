"""
python -m tutorial run [--topic "WooCommerce product variations"] [--lang bn] [--minutes 8] [--dry-run]
"""
import argparse
import sys

from config import setup_logging


def main() -> int:
    setup_logging()
    p = argparse.ArgumentParser(prog="python -m tutorial")
    p.add_argument("command", nargs="?", default="run", choices=["run"])
    p.add_argument("--topic", default=None)
    p.add_argument("--lang", default=None, choices=["en", "bn"])
    p.add_argument("--minutes", type=float, default=None)
    p.add_argument("--dry-run", action="store_true")
    a = p.parse_args()
    from tutorial.pipeline import run
    r = run(topic=a.topic, language=a.lang, minutes=a.minutes, dry_run=a.dry_run)
    if r is None:
        return 1
    print(f"{r.state}: {r.out_dir}" + (f" → https://youtu.be/{r.video_id}" if r.video_id else ""))
    return 0 if r.state in ("scheduled", "ready", "held") else 1


if __name__ == "__main__":
    sys.exit(main())
