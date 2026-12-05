"""
Talk to the AI Operations Manager from a terminal.

  python -m ops                      interactive chat
  python -m ops "how are my channels doing?"
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


async def _print_event(ev: dict) -> None:
    if ev.get("type") == "tool_start":
        print(f"  · {ev['tool']} …", flush=True)


async def _main(argv: list[str]) -> int:
    from config import setup_logging
    setup_logging()
    from ops import manager
    cid = None
    if argv:
        out = await manager.chat(" ".join(argv), source="cli", on_event=_print_event)
        print(out["reply"])
        return 0
    print("AI Operations Manager — type your message (empty line or Ctrl+C to quit)")
    while True:
        try:
            msg = input("\nyou › ").strip()
        except (EOFError, KeyboardInterrupt):
            return 0
        if not msg:
            return 0
        try:
            out = await manager.chat(msg, cid, source="cli", on_event=_print_event)
        except manager.ManagerUnavailable as exc:
            print(f"⚠ {exc}")
            continue
        cid = out["conversation_id"]
        print("\nmanager › " + out["reply"])
        for a in out["actions"]:
            if a["status"] == "queued":
                print(f"  ⏳ waiting for approval [{a['action_id']}]: {a['summary']}")


if __name__ == "__main__":
    sys.exit(asyncio.run(_main(sys.argv[1:])))
