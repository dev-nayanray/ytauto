"""
One structured-output Claude request: send a prompt + JSON schema, get a dict back.

Structured outputs (output_config.format = json_schema) guarantee the reply
parses — no more stripping ```json fences or failing on a stray sentence.
Server-side refusal fallback is enabled. Raises ClaudeUnavailable with a
human-readable reason instead of leaking SDK exceptions to the dashboard.
"""
from __future__ import annotations

import json
import logging

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "claude-opus-5-5"
BETAS = ["server-side-fallback-2026-07-01"]


class ClaudeUnavailable(RuntimeError):
    pass


def ask_json(schema: dict, prompt: str, stage: str, system: str = "", effort: str = "medium",
             model: str = DEFAULT_MODEL, max_tokens: int = 16000, keyword: str = "") -> dict:
    from config import ANTHROPIC_API_KEY
    if not ANTHROPIC_API_KEY:
        raise ClaudeUnavailable("ANTHROPIC_API_KEY is not set — add it in ⚙ Settings")
    try:
        from cost_tracker import is_anthropic_known_exhausted
        if is_anthropic_known_exhausted():
            raise ClaudeUnavailable("Anthropic credit is exhausted — check Plans & Billing in the Anthropic console")
    except ImportError:
        pass
    try:
        import ai_guard
        ok, why = ai_guard.check(stage=stage)
    except Exception:
        ok, why = True, ""
    if not ok:
        raise ClaudeUnavailable(f"This AI feature is off: {why}. Turn it on in Costs -> AI switches.")
    import anthropic
    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
    kw = dict(model=model, max_tokens=max_tokens, betas=BETAS, fallbacks="default",
              output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
              messages=[{"role": "user", "content": prompt}])
    if system:
        kw["system"] = system
    try:
        import ai_guard
        _token = ai_guard.current_stage.set(stage)
    except Exception:
        _token = None
    try:
        if max_tokens > 16000:
            # The SDK refuses long non-streaming requests (HTTP timeouts): stream, then take the final message.
            with client.beta.messages.stream(**kw) as stream:
                resp = stream.get_final_message()
        else:
            resp = client.beta.messages.create(**kw)
    except anthropic.AuthenticationError:
        raise ClaudeUnavailable("Anthropic rejected the API key — check it in ⚙ Settings") from None
    except anthropic.RateLimitError:
        raise ClaudeUnavailable("Claude is rate-limited right now — try again in a minute") from None
    except anthropic.APIConnectionError:
        raise ClaudeUnavailable("Could not reach the Claude API — check the internet connection") from None
    except anthropic.APIStatusError as exc:
        try:
            from cost_tracker import record_anthropic_failure
            record_anthropic_failure(exc)
        except Exception:
            pass
        raise ClaudeUnavailable(f"Claude API error {exc.status_code}: {exc.message}") from None
    finally:
        if _token is not None:
            import ai_guard
            ai_guard.current_stage.reset(_token)
    try:
        from cost_tracker import log_usage, record_anthropic_success
        log_usage(stage, resp.model, resp.usage.input_tokens, resp.usage.output_tokens, keyword=keyword)
        record_anthropic_success()
    except Exception:
        pass
    if resp.stop_reason == "refusal":
        raise ClaudeUnavailable("Claude declined this request")
    if resp.stop_reason == "max_tokens":
        raise ClaudeUnavailable("Claude's answer was cut off — try again")
    texts = [b.text for b in resp.content if b.type == "text" and b.text.strip()]
    if not texts:
        raise ClaudeUnavailable("Claude returned an empty answer")
    try:
        return json.loads(texts[-1])
    except json.JSONDecodeError as exc:
        raise ClaudeUnavailable(f"Claude's answer was not valid JSON ({exc})") from None
