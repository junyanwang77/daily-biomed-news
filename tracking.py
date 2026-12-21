"""Long-term medical event tracking ledger (stored outside Git in ~/.local/state/daily-biomed-news/)."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

DEFAULT_STATE_ROOT = Path.home() / ".local" / "state" / "daily-biomed-news"
LEDGER_FILENAME = "tracking_ledger.json"

TRACKABLE_STAGES = frozenset({
    "已获批上市",
    "上市审评中",
    "III期临床",
    "监管与行业动态",
})


def load_ledger(state_root: Path = DEFAULT_STATE_ROOT) -> list[dict]:
    path = state_root / LEDGER_FILENAME
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data.get("events", []) if isinstance(data, dict) else []
    except Exception:
        return []


def format_active_ledger(events: list[dict], *, limit: int = 12) -> str:
    active = [e for e in events if e.get("status", "active") == "active"][-limit:]
    if not active:
        return "- （暂无长期追踪事件）"
    lines = []
    for e in reversed(active):
        lines.append(
            f"- [{e.get('last_seen', '')}] {e.get('title', '')}（{e.get('stage', '')}｜{e.get('disease_area', '')}）"
        )
    return "\n".join(lines)


def update_ledger(
    briefing: dict,
    issue_date: str,
    state_root: Path = DEFAULT_STATE_ROOT,
    *,
    max_entries: int = 100,
) -> list[dict]:
    """Record trackable medical milestones & watchlist items without forcing daily watchlist display."""
    state_root.mkdir(parents=True, exist_ok=True)
    events = load_ledger(state_root)
    by_title = {e["title"]: e for e in events if "title" in e}

    candidates: list[dict] = []
    for st in briefing.get("stories", []):
        if st.get("stage") in TRACKABLE_STAGES:
            candidates.append({
                "title": st["title"].strip(),
                "stage": st["stage"],
                "disease_area": st.get("disease_area", ""),
                "note": st.get("distance_to_patients", "")[:120],
            })
    for wl in briefing.get("watchlist", []):
        candidates.append({
            "title": wl["title"].strip(),
            "stage": wl.get("stage", "监管与行业动态"),
            "disease_area": "持续关注",
            "note": wl.get("follow_up", "")[:120],
        })

    for item in candidates:
        existing = by_title.get(item["title"])
        if existing:
            existing["last_seen"] = issue_date
            existing["stage"] = item["stage"]
            existing["note"] = item["note"]
        else:
            rec = {
                "title": item["title"],
                "stage": item["stage"],
                "disease_area": item["disease_area"],
                "first_seen": issue_date,
                "last_seen": issue_date,
                "status": "active",
                "note": item["note"],
            }
            events.append(rec)
            by_title[item["title"]] = rec

    events = events[-max_entries:]
    payload = {
        "version": 1,
        "updated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "events": events,
    }
    (state_root / LEDGER_FILENAME).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return events
