"""
AI Operations Manager — one supervisor above every pipeline, channel and engine.

  ops/store.py      SQLite tables: conversations, messages, pending actions, audit log, reports
  ops/settings.py   autonomy level, schedules, budget guard (kv_state "ops_settings")
  ops/inventory.py  one view of every video across the main / meditation / tutorial pipelines
  ops/tools.py      the tools the manager can call, each with a risk tier
  ops/actions.py    policy: run a tool now, ask for approval, or refuse; audit everything
  ops/manager.py    the conversational Claude tool loop (Phase 2)
  ops/auditor.py    per-video and per-channel scorecards (Phase 3)
  ops/reports.py    daily brief / weekly report / on-demand reports (Phase 4)
  ops/scheduler.py  operations calendar and background loops (Phase 4)
  ops/watchdog.py   health checks and safe self-repair (Phase 5)
"""
