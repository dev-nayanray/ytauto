"""
Command line for the meditation channel.

  python -m meditation                       # one video, rotating theme, target length
  python -m meditation --minutes 45 --theme rain_sleep
  python -m meditation --count 2 --dry-run   # render + check, don't upload
  python -m meditation auth                  # connect the meditation YouTube channel (once)
  python -m meditation themes                # list themes
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def main(argv: list[str] | None = None) -> int:
    from config import setup_logging
    setup_logging()
    from meditation import settings as med_settings
    from meditation.themes import THEMES

    p = argparse.ArgumentParser(prog="python -m meditation", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", nargs="?", default="run", choices=["run", "auth", "themes"])
    p.add_argument("--count", type=int, default=1)
    p.add_argument("--minutes", type=float, default=None, help="video length (clamped to min/max settings)")
    p.add_argument("--theme", choices=sorted(THEMES), default=None)
    p.add_argument("--dry-run", action="store_true", help="render and check, but don't upload")
    p.add_argument("--custom-theme", default="", help="your own theme, e.g. 'Kyoto temple garden in rain'")
    p.add_argument("--mood", default="", help="night | day | dusk | warm_indoor | mystical")
    p.add_argument("--purpose", default="", help="sleep | relaxation | meditation | focus")
    p.add_argument("--clips", type=int, default=None, help="different real clips in this video (4-40)")
    a = p.parse_args(argv)

    s = med_settings.load()
    if a.command == "themes":
        for key, th in THEMES.items():
            print(f"{key:16} {th['label']:28} {th['purpose']}")
        return 0
    if a.command == "auth":
        from meditation.publish import connect_channel
        print("A browser window will open — pick the MEDITATION channel (brand account) there.")
        print(f"Connected: {connect_channel(s)}  (token saved to {s.token_path.name})")
        return 0

    from meditation.pipeline import run
    from meditation.custom import clean_brief
    try:
        brief = clean_brief({"text": a.custom_theme, "mood": a.mood, "purpose": a.purpose, "clips": a.clips})
    except ValueError as exc:
        p.error(str(exc))
    results = run(count=a.count, theme=a.theme, minutes=a.minutes, dry_run=a.dry_run, brief=brief)
    for r in results:
        print(f"{r.state:12} {r.slug}  {r.video_id or ''}  {'; '.join(r.reasons)}")
    return 0 if results and all(r.state in ("scheduled", "gate_passed") for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
