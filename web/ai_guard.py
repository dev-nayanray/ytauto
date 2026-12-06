"""AI spend guard routes: see each paid AI feature's spend, switch it on/off, set its daily limit."""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

router = APIRouter()


@router.get("/api/ai-guard")
async def ai_guard_report() -> JSONResponse:
    import ai_guard
    return JSONResponse(ai_guard.report())


@router.post("/api/ai-guard/feature")
async def ai_guard_feature(request: Request) -> JSONResponse:
    import ai_guard
    try:
        body = await request.json()
    except Exception:
        body = {}
    key = str((body or {}).get("key") or "")
    try:
        kw = {}
        if "enabled" in body:
            kw["enabled"] = bool(body["enabled"])
        if "daily_cap_usd" in body:
            cap = body["daily_cap_usd"]
            kw["daily_cap_usd"] = None if cap in (None, "") else float(cap)
        ai_guard.set_feature(key, **kw)
    except (TypeError, ValueError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return JSONResponse({"ok": True, **ai_guard.report()})


@router.post("/api/ai-guard/master")
async def ai_guard_master(request: Request) -> JSONResponse:
    import ai_guard
    try:
        body = await request.json()
    except Exception:
        body = {}
    ai_guard.set_master(bool((body or {}).get("enabled", True)))
    return JSONResponse({"ok": True, **ai_guard.report()})
