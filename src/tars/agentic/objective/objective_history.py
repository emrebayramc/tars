"""Verify historical user text before it can authorize an objective revision."""
from __future__ import annotations


def _resume_candidates(state, turn_id, limit=8):
    history = state.get("history")
    if not isinstance(history, list):
        return []
    positions = [
        index for index, entry in enumerate(history)
        if isinstance(entry, dict) and entry.get("role") == "user"
        and entry.get("turn_uid") == turn_id
    ]
    if len(positions) != 1:
        return []
    turns = state.get("turns")
    statuses = {
        turn.get("turn_uid"): turn.get("status")
        for turn in turns if isinstance(turn, dict) and isinstance(turn.get("turn_uid"), str)
    } if isinstance(turns, list) else {}
    candidates = []
    seen = set()
    for entry in reversed(history[:positions[0]]):
        if not isinstance(entry, dict) or entry.get("role") != "user":
            continue
        uid, text = entry.get("turn_uid"), entry.get("content")
        if not isinstance(uid, str) or not uid or len(uid) > 64 or uid == turn_id or uid in seen:
            continue
        seen.add(uid)
        if not isinstance(text, str) or not text.strip():
            continue
        candidates.append({
            "turn_uid": uid, "user_text": text, "status": statuses.get(uid) or "unknown",
        })
    if limit is not None and len(candidates) > limit:
        return candidates[:limit - 1] + [candidates[-1]]
    return candidates


def _objective_source_text(state, item, transition, tree=None):
    source_uid = transition.objective_source_turn_uid
    quote = transition.objective_source_quote
    if not source_uid or not quote.strip():
        return None
    expected_resume_uid = "" if source_uid == item.source.turn_id else source_uid
    if (transition.intent == "continuation"
            and transition.resume_source_turn_uid != expected_resume_uid):
        return None
    if source_uid == item.source.turn_id:
        return item.user_text if quote in item.user_text else None
    if transition.intent not in {"continuation", "correction"}:
        return None
    for entry in _resume_candidates(state, item.source.turn_id, limit=None):
        if (entry["turn_uid"] == source_uid and quote in entry["user_text"]
                and (transition.intent != "continuation" or entry["status"] != "completed"
                     or (tree is not None and any(
                         prior.source.turn_id == source_uid
                         and prior.user_text == entry["user_text"]
                         and prior.status == "needs_clarification"
                         for prior in tree.interpretations.values()
                     )))):
            return entry["user_text"]
    return None


def _objective_source_verified(state, item, transition, tree=None):
    return _objective_source_text(state, item, transition, tree) is not None
