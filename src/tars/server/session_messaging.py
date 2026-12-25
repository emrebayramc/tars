"""Find a user's other sessions, in any project, and store messages between them."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from tars.server.chat_state import _now_utc
from tars.server.repository_context import repository_display_name
from tars.server.session_listing import list_sessions, session_display_title
from tars.server.session_store import (
    schedule_session_checkpoint,
    session_owner,
    session_persistence_authority,
)

if TYPE_CHECKING:
    from tars.server.server_context import ServerContext


def apply_session_message_event(state: dict[str, Any], event: Any) -> None:
    if not isinstance(event, dict) or event.get("kind") != "session_message":
        return
    message = event["message"]
    inbox = state.get("_session_inbox") or []
    if any(item["message_id"] == message["message_id"] for item in inbox):
        return
    # Replace the list: snapshots may be copying the previous one.
    state["_session_inbox"] = [*inbox, dict(message)]


def attach_session_messaging(ctx: ServerContext, sid: str, state: dict[str, Any]) -> None:
    """Give tools a narrow, owner-scoped view of the server's other sessions."""
    def running(session_id: str) -> bool:
        return bool((ctx.sessions.get(session_id) or {}).get("_turn_in_flight"))

    def list_peers(query: str, limit: int) -> list[dict[str, Any]]:
        needle = query.casefold()
        peers = [
            item for item in list_sessions(
                working_dir=ctx.working_dir, user_id=session_owner(state), per_repository_limit=0,
            )
            if item["id"] != sid and (not needle or any(
                needle in item[field].casefold()
                for field in ("id", "title", "repository_name", "working_dir")
            ))
        ]
        return [{
            "session_id": item["id"], "title": item["title"],
            "project": item["repository_name"], "working_dir": item["working_dir"],
            "updated_at": item["updated_at"],
            "status": "running" if running(item["id"]) else "idle",
        } for item in peers[:limit]]

    def send(target_id: str, text: str, message_id: str) -> dict[str, Any] | None:
        """Store one message durably; None means the owner has no such session."""
        from tars.server.server_context import reuse_existing_state, signal_session_update

        target = reuse_existing_state(ctx, sid=target_id, user_id=session_owner(state))
        if target is None:
            return None
        event = {"kind": "session_message", "message": {
            "message_id": f"{sid}:{message_id}", "from_session_id": sid,
            "from_title": session_display_title(state),
            "from_project": repository_display_name(str(state.get("working_dir") or "")),
            "sent_at": _now_utc(), "text": text,
        }}
        with session_persistence_authority(target) as allowed:
            if not allowed or not target["_session_journal"](event):
                return None
            apply_session_message_event(target, event)
            in_turn = bool(target.get("_turn_in_flight"))
            if not in_turn:
                target["updated_at"] = event["message"]["sent_at"]
                schedule_session_checkpoint(
                    working_dir=ctx.working_dir, session_id=target_id, state=target,
                )
        signal_session_update(ctx, target_id)
        return {
            "message_id": event["message"]["message_id"], "session_id": target_id,
            "title": session_display_title(target), "recipient_status": "running" if in_turn else "idle",
        }

    state["_list_peer_sessions"] = list_peers
    state["_send_session_message"] = send
