"""
Content-policy check for topics and scripts.

A new, small channel is judged harshly by YouTube for topics in its
"Your Money or Your Life" / sensitive categories, and for off-niche content
(e.g. "this is the top AI chip stock to buy" on an AI-tools tutorial
channel — a real topic this pipeline produced). This module flags such
topics so they are never auto-published:

* research.py drops flagged candidates before spending scoring calls
* quality_gate.py fails the gate (video goes to the human review queue)

It is deliberately a small, transparent keyword list — easy to read and
extend in one place — not an opaque classifier. Add patterns to
``_RULES``; set ``content_policy_extra_blocklist`` (list of phrases) in
channel settings for channel-specific bans.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# (category, human reason, pattern)
_RULES: list[tuple[str, str, re.Pattern]] = [
    ("financial_advice", "reads as investment advice (stocks/crypto picks, returns)",
     re.compile(r"\b(stocks?|shares?|crypto(currency)?|coins?|tokens?|etf)s?\b.{0,40}\b(to buy|to invest|buy now|"
                r"will (moon|explode|10x)|price prediction)\b|\b(best|top)\b.{0,30}\b(stocks?|crypto|coins?)\b.{0,15}\b(buy|invest)", re.I)),
    ("guaranteed_income", "promises guaranteed or unrealistic income",
     re.compile(r"\b(guaranteed|passive)\b.{0,20}\$\s?\d|\$\s?\d[\d,]*\s?(per|a|/)\s?(day|hour)\b.{0,30}\b(guaranteed|no work|easy)|"
                r"\bget rich (quick|fast)\b", re.I)),
    ("medical", "makes medical or health-treatment claims",
     re.compile(r"\b(cure[sd]?|treat(s|ment)?|diagnos(e|is)|heal(s)?)\b.{0,30}\b(cancer|diabetes|depression|anxiety|"
                r"disease|covid|adhd|autism)\b", re.I)),
    ("gambling", "gambling / betting content",
     re.compile(r"\b(sports ?bet(ting)?|betting (sites?|apps?|odds|tips|strateg(y|ies)|systems?|platforms?|bonus(es)?)|"
                r"bet(ting)? on (football|soccer|cricket|sports|horses?|matches|games)|online bets?|bookmakers?|"
                r"casinos?|gambling|slot machines?|poker bots?|roulette)\b", re.I)),
    ("piracy", "piracy or bypassing paid software / paywalls",
     re.compile(r"\b(cracked (software|version|apk|app)|crack (download|for (windows|mac|pc))|(windows|office|photoshop|software|idm) crack|keygen|"
                r"pirat(e|ed) (software|movies|games)|bypass (paywall|license|activation)|free (download )?full version|"
                r"modded apk|unlock premium for free)\b", re.I)),
    ("deception", "impersonation, cheating or deceptive use of AI",
     re.compile(r"\b(deepfake|voice clone) (of|a) (celebrity|someone|your boss)|\b(cheat|cheating) (on|in) (exams?|tests?)\b|"
                r"\bundetectable ai (essay|homework)\b|\bfake (reviews|id|documents)\b", re.I)),
    ("adult", "adult content", re.compile(r"\b(nsfw|nude|porn|onlyfans)\b", re.I)),
    ("politics", "elections / partisan politics (off-niche, high scrutiny)",
     re.compile(r"\b(elections?|democrats?|republicans?|trump|biden|campaign ads?|presidential race)\b", re.I)),
]


@dataclass
class PolicyResult:
    ok: bool
    issues: list[tuple[str, str]]          # (category, reason)

    @property
    def reasons(self) -> list[str]:
        return [f"content policy — {cat}: {why}" for cat, why in self.issues]


def _extra_blocklist() -> list[str]:
    try:
        import channel_settings
        return [p.strip().lower() for p in channel_settings.get("content_policy_extra_blocklist", []) or [] if p.strip()]
    except Exception:
        return []


def check_text(text: str) -> PolicyResult:
    text = text or ""
    issues: list[tuple[str, str]] = []
    for category, reason, pattern in _RULES:
        if pattern.search(text):
            issues.append((category, reason))
    low = text.lower()
    for phrase in _extra_blocklist():
        if phrase in low:
            issues.append(("channel_blocklist", f"matches blocked phrase '{phrase}'"))
    return PolicyResult(ok=not issues, issues=issues)


def check_topic(keyword: str) -> PolicyResult:
    """Fast check on a keyword/title only."""
    return check_text(keyword)
