from __future__ import annotations

import base64
import datetime as dt
import hashlib
import io
import logging
import os
import platform
import re
import secrets
import uuid
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request, UploadFile

from tars.agentic.model.active_model_state import clear_active_model_state
from tars.agentic.usage.execution_budget import filter_legacy_execution_budget_questions
from tars.approved_plan import revoke_approved_plan
from tars.attachments import attachment_summary, is_image_mime
from tars.chat_text import (
    CSV_MIME,
    MAX_TEXT_BYTES,
    TEXT_MIME,
    text_attachment_context,
    text_preview,
    uploads_dir,
)
from tars.server.auth import LOCAL_USER_ID
from tars.server.turn_journal import begin_turn, finalize_turn, interrupt_open_turns
from tars.transcripts import append_event, record_assistant, record_user
from tars.utils import normalize

_log = logging.getLogger("tars.server")


def _new_state(
    *, working_dir: str, user_id: str = LOCAL_USER_ID,
) -> dict[str, Any]:
    return {
        "session_id": "",
        "created_at": "",
        "updated_at": "",
        "title": "",
        "session_active": True,
        "working_dir": working_dir,
        "user_id": user_id,
        "assistant_text": "",
        "user_text": "",
        "user_text_norm": "",
        "action": None,
        "action_input": None,
        "project_name": None,
        "history": [],
        "system": {
            "os": platform.system(),
            "platform": platform.platform(),
            "machine": platform.machine(),
            "home": os.path.expanduser("~"),
        },
        "pending_tool": None,
        "review_text": "",
        "last_agent": "",
        "last_engine": "",
        "last_exception": "",
        "last_intent": "",
        "turns": [],
    }


def _now_utc() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _validated_session_id(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > 128:
        return None
    if any(not (ch.isascii() and (ch.isalnum() or ch in {"-", "_"})) for ch in text):
        return None
    return text


def _session_id(request: Request) -> str | None:
    return _validated_session_id(request.cookies.get("tars_session"))


def _request_session_id(request: Request) -> str | None:
    sid = _session_id(request)
    explicit_sid = _validated_session_id(request.query_params.get("session_id"))
    allow_explicit = (os.environ.get("TARS_ALLOW_EXPLICIT_SESSION_ID") or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    if explicit_sid and allow_explicit:
        _log.warning("accepting explicit session_id from query parameter")
        return explicit_sid
    return sid


def _extract_pdf_text(data: bytes) -> str:
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    max_pages = 24
    max_chars = 12000
    try:
        reader = PdfReader(io.BytesIO(data))
        page_count = min(len(reader.pages), max_pages)
    except PyPdfError as exc:
        _log.warning("PDF attachment text extraction skipped: unreadable PDF: %s", exc)
        return ""
    parts: list[str] = []
    consumed = 0
    for page_index in range(page_count):
        try:
            text = (reader.pages[page_index].extract_text() or "").strip()
        except PyPdfError as exc:
            _log.warning("PDF attachment text extraction skipped page %d: %s", page_index + 1, exc)
            continue
        if not text:
            continue
        chunk = f"[Page {page_index + 1}]\n{text}"
        remaining = max_chars - consumed
        if remaining <= 0:
            break
        if len(chunk) > remaining:
            chunk = chunk[:remaining]
        parts.append(chunk)
        consumed += len(chunk)
        if consumed >= max_chars:
            break
    return "\n\n".join(parts)


def _save_uploads(*, sid: str, files: list[UploadFile]) -> list[dict[str, str]]:
    if _validated_session_id(sid) != sid:
        raise HTTPException(status_code=400, detail="Invalid chat session ID for uploads.")
    base = uploads_dir() / sid
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    saved: list[dict[str, str]] = []
    with ExitStack() as rollback:
        for file in files:
            dest, data, item = _prepare_upload(file, base)
            with dest.open("xb") as output:
                rollback.callback(dest.unlink, missing_ok=True)
                output.write(data)
            saved.append(item)
        rollback.pop_all()
    return saved


def _prepare_upload(file: UploadFile, base: Path) -> tuple[Path, bytes, dict[str, str]]:
    name = (file.filename or "upload").strip() or "upload"
    suffix = Path("".join(ch for ch in name if ch.isalnum() or ch in {".", "-", "_"})).suffix.lower()
    mime = (file.content_type or "").partition(";")[0].strip().lower() or "application/octet-stream"
    if suffix == ".csv" or mime == CSV_MIME:
        suffix, mime = ".csv", CSV_MIME
    elif suffix == ".pdf" or mime == "application/pdf":
        suffix, mime = ".pdf", "application/pdf"
    elif not is_image_mime(mime):
        suffix, mime = ".txt", TEXT_MIME
    elif suffix not in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
        suffix = ".bin"

    attachment_id = secrets.token_hex(12)
    dest = base / f"{attachment_id}{suffix}"
    is_text = mime in (CSV_MIME, TEXT_MIME)
    data = file.file.read(MAX_TEXT_BYTES + 1) if is_text else file.file.read()
    item = {"path": str(dest), "mime": mime, "name": name}
    if is_text:
        if len(data) > MAX_TEXT_BYTES:
            raise HTTPException(status_code=413, detail=f"{name} exceeds the 10 MB limit for CSV and text files.")
        try:
            item.update(text_preview(data, mime))
        except ValueError as exc:
            raise HTTPException(
                status_code=422,
                detail=f"{name} is not an image, a PDF, or a UTF-8 or UTF-16 CSV or text file.",
            ) from exc
        item["attachment_id"] = attachment_id
    elif is_image_mime(mime):
        item["data_url"] = f"data:{mime};base64," + base64.b64encode(data).decode("ascii")
    elif mime == "application/pdf":
        extracted = _extract_pdf_text(data).strip()
        if extracted:
            item["extracted_text"] = extracted
    return dest, data, item


def _next_turn_id(state: dict[str, Any]) -> int:
    turn_id = state.get("_turn_counter", 0) + 1
    state["_turn_counter"] = turn_id
    return turn_id


def _apply_user_message(
    state: dict[str, Any],
    text: str,
    attachments: list[dict[str, str]],
    *,
    internal: bool = False,
    source: str | None = None,
    question_answers: list[dict[str, Any]] | None = None,
    selected_next_action_source: str = "",
    record_event: bool = True,
) -> None:
    from tars.server.approval_admission_recovery import RETRY_MANIFESTS, UNSTARTED_APPROVAL
    from tars.server.turn_cancellation import CANCELLATION_COMMIT

    state.pop(RETRY_MANIFESTS, None)
    state.pop(UNSTARTED_APPROVAL, None)
    state.pop(CANCELLATION_COMMIT, None)
    revoke_approved_plan(state)
    now = _now_utc()
    resolved_answers = list(question_answers or [])
    if not resolved_answers:
        state.pop("_resolved_question_answers", None)
        state.pop("_last_question_answers", None)
        state.pop("_last_question_answer", None)
    if not internal:
        interrupted = interrupt_open_turns(
            state,
            updated_at=now,
            reason="User superseded the active turn with a newer message before it could finish.",
            assistant_text=(
                "Superseded by your follow-up message before this turn could produce a "
                "response. Continuing from the newer message instead."
            ),
        )
        if interrupted:
            state["updated_at"] = now
            background_scope = (state.get("_current_turn_id"), state.get("_turn_token"))
            state["_turn_token"] = str(uuid.uuid4())
            from tars.agentic.subagents.background_delivery import cancel_running_background

            cancel_running_background(state, scope=background_scope)
            state.pop("_running_turn_id", None)

    state["user_text"] = text
    state["user_text_norm"] = normalize(text)

    turn_id = _next_turn_id(state)
    turn_uid = str(uuid.uuid4())
    state["_current_turn_id"] = turn_id
    state["_current_turn_uid"] = turn_uid
    state["_running_turn_id"] = turn_id

    content = text
    summary = attachment_summary(attachments)
    if summary:
        content = (content + "\n\n" if content else "") + summary

    text_context = text_attachment_context(attachments)
    if text_context:
        content = (content + "\n\n" if content else "") + text_context
        for key, mime in (("csv_attachment_ids", CSV_MIME), ("text_attachment_ids", TEXT_MIME)):
            state[key] = [
                *state.get(key, ()),
                *(item["attachment_id"] for item in attachments if item.get("mime") == mime),
            ]

    pdf_contexts: list[str] = []
    for attachment in attachments:
        if not isinstance(attachment, dict):
            continue
        if str(attachment.get("mime") or "").strip().lower() != "application/pdf":
            continue
        extracted = str(attachment.get("extracted_text") or "").strip()
        if not extracted:
            continue
        name = str(attachment.get("name") or "document.pdf").strip() or "document.pdf"
        pdf_contexts.append(f"[{name}]\n{extracted}")
    if pdf_contexts:
        content = (
            (content + "\n\n" if content else "")
            + "Extracted PDF text:\n"
            + "\n\n".join(pdf_contexts)
        )
    entry: dict[str, Any] = {
        "role": "internal" if source else "user",
        "content": content,
        "turn_id": turn_id,
        "turn_uid": turn_uid,
    }
    if entry["role"] == "user":
        from tars.agentic.primary.primary_request_provenance import RequestAdmission

        entry["extras"] = RequestAdmission(request_admission="primary").model_dump()
    if source:
        entry["source"] = source
    if resolved_answers:
        entry.setdefault("extras", {})["question_answers"] = resolved_answers
    if selected_next_action_source:
        entry.setdefault("extras", {})["selected_next_action_source"] = selected_next_action_source
    if attachments:
        entry["user_text"] = text
        entry["attachment_names"] = [str(attachment.get("name") or "attachment") for attachment in attachments]
        entry["_images"] = [
            {"data_url": attachment["data_url"], "mime": attachment.get("mime", "image/png")}
            for attachment in attachments
            if attachment.get("data_url")
            and is_image_mime(str(attachment.get("mime") or "").strip())
        ]
    state["history"].append(entry)
    sid = state.get("session_id") or ""
    if sid and record_event:
        if source:
            append_event(
                sid,
                {
                    "role": "internal",
                    "content": content,
                    "source": source,
                    "turn_id": turn_id,
                    "turn_uid": turn_uid,
                },
            )
        else:
            record_user(sid, content, turn_id=turn_id, turn_uid=turn_uid)
    begin_turn(
        state, turn_id=turn_id, turn_uid=turn_uid, user_text=content, created_at=now
    )
    if source:
        state["turns"][-1]["source"] = source
    if resolved_answers:
        state["turns"][-1]["extras"] = {"question_answers": resolved_answers}
    if selected_next_action_source:
        state["turns"][-1].setdefault("extras", {})[
            "selected_next_action_source"
        ] = selected_next_action_source
    state["assistant_text"] = ""
    state["review_text"] = ""
    state.pop("_terminal_next_action", None)
    state.pop("_terminal_failure", None)
    state.pop("_turn_action_log", None)
    state.pop("_pending_questions", None)
    state.pop("_pending_questions_preamble", None)
    state.pop("_pending_question_turn_id", None)
    state["user_text"] = content
    state["user_text_norm"] = normalize(content)
    state["attachments"] = attachments
    state["updated_at"] = now


def _append_assistant(state: dict[str, Any]) -> None:
    from tars.turn_steering import steering_lock

    with steering_lock(state):
        if (state.get("assistant_text") or "").strip():
            state["_terminal_steering_fence"] = state.get("_current_turn_uid")
        _append_assistant_locked(state)


def _append_assistant_locked(state: dict[str, Any]) -> None:
    out = (state.get("assistant_text") or "").strip()
    if not out:
        _log.info(
            "_append_assistant: empty assistant_text — "
            "turn was superseded or cancelled, skipping"
        )
        return
    from tars.server.confirmation import current_plan_approval, current_tool_approval

    turn_uid = state.get("_current_turn_uid")
    agent = (state.get("last_agent") or "").strip()
    engine = (state.get("last_engine") or "").strip()
    tag = ""
    if agent and engine:
        tag = f"{agent}/{engine}"
    elif agent:
        tag = agent
    elif engine:
        tag = engine
    turn_id = state.get("_current_turn_id")
    message: dict[str, Any] = {"role": "assistant", "content": out}
    if turn_id is not None:
        message["turn_id"] = turn_id
    if turn_uid:
        message["turn_uid"] = turn_uid
    if tag:
        message["tag"] = tag
    action_log = (state.pop("_turn_action_log", None) or "").strip()
    if action_log:
        message["action_log"] = action_log
    extras: dict[str, Any] = {}
    from tars.runtime_context import turn_scratch
    from tars.turn_steering import steering_ids

    accepted = steering_ids(state)
    if accepted:
        submitted = turn_scratch(state).get("_steering_model_ids", [])
        extras["steering_delivery"] = {
            "submitted_message_ids": list(submitted),
            "unprocessed_message_ids": [key for key in accepted if key not in submitted],
        }
    from tars.agentic.tools.tool_availability import current_tool_notices

    notices = current_tool_notices(state)
    if notices:
        extras["tool_availability"] = [dict(notice) for notice in notices]
    turn = next((item for item in reversed(state.get("turns") or [])
                 if item.get("turn_uid") == turn_uid and item.get("turn_id") == turn_id), {})
    replies = (turn.get("extras") or {}).get("steering_replies")
    if isinstance(replies, list) and replies:
        extras["steering_replies"] = [dict(reply) for reply in replies if isinstance(reply, dict)]
    assessment = (turn.get("extras") or {}).get("delivery_assessment")
    if isinstance(assessment, dict):
        extras["delivery_assessment"] = assessment
    next_action = state.pop("_terminal_next_action", None)
    if (isinstance(next_action, dict) and isinstance(next_action.get("kind"), str)
            and next_action["kind"] in {"execute", "wait", "input"}):
        extras["next_action"] = next_action
    checkpoint = state.pop("_iteration_checkpoint", None)
    if (isinstance(checkpoint, dict) and checkpoint.get("turn_id") == turn_id
            and checkpoint.get("turn_uid") == turn_uid):
        extras["iteration_checkpoint"] = checkpoint
    failure = state.pop("_terminal_failure", None)
    if (out.startswith("ERROR:") and isinstance(failure, dict)
            and failure.get("turn_uid") == turn_uid
            and failure.get("turn_token") == state.get("_turn_token")
            and failure.get("stage") in {"semantic_intake", "llm_stream"}):
        extras["failure"] = {"stage": failure["stage"], "kind": failure.get("kind")}
    review = (state.get("review_text") or "").strip()
    if review:
        extras["review_text"] = review
    if current_tool_approval(state, turn_uid):
        extras["approval"] = "tool"
    elif current_plan_approval(state, turn_uid):
        extras["approval"] = "plan"
    pending_questions = filter_legacy_execution_budget_questions(state.get("_pending_questions"))
    if pending_questions:
        extras["questions"] = pending_questions
        state["_pending_question_turn_id"] = turn_id
        preamble = state.get("_pending_questions_preamble")
        if isinstance(preamble, str) and preamble.strip():
            extras["questions_preamble"] = preamble.strip()
    if extras:
        message["extras"] = extras
    state["history"].append(message)
    sid = state.get("session_id") or ""
    if sid:
        record_assistant(
            sid, out, turn_id=turn_id, turn_uid=str(turn_uid or ""), tag=tag, extras=extras or None
        )
    status = "completed"
    if extras.get("approval") in {"tool", "plan"}:
        status = "awaiting_approval"
    elif extras.get("questions"):
        status = "awaiting_question"
    elif out.startswith("ERROR:"):
        status = "failed"
    finalize_turn(
        state,
        turn_id=turn_id,
        status=status,
        updated_at=_now_utc(),
        assistant_text=out,
        extras=extras or None,
    )
    state["assistant_text"] = ""
    state["review_text"] = ""
    if not extras.get("questions"):
        state.pop("_pending_questions", None)
        state.pop("_pending_questions_preamble", None)
        state.pop("_pending_question_turn_id", None)
    state["last_agent"] = ""
    state["last_engine"] = ""
    state.pop("_turn_evidence_rounds", None)
    state.pop("_session_checkpoint", None)
    revoke_approved_plan(state)
    if state.get("_running_turn_id") == turn_id:
        state.pop("_running_turn_id", None)
    clear_active_model_state(state)
    state["updated_at"] = _now_utc()


def prepare_pending_plan_approval(state: dict[str, Any], plan_text: str) -> None:
    text = plan_text.strip()
    if not text:
        return
    working_dir = Path(str(state.get("working_dir") or "")).expanduser()
    if not working_dir.is_dir():
        return
    plans_dir = working_dir / ".tars" / "tmp" / "plans"
    plans_dir.mkdir(parents=True, exist_ok=True)
    raw_session_id = str(state.get("session_id") or "session")
    session_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", raw_session_id)[:80] or "session"
    turn_id = state.get("_current_turn_id") or "turn"
    path = plans_dir / f"plan-{session_id}-{turn_id}.md"
    path.write_text(text + "\n", encoding="utf-8")
    state["_pending_plan"] = {
        "text": text,
        "file_path": str(path),
        "sha256": hashlib.sha256((text + "\n").encode("utf-8")).hexdigest(),
        "turn_id": turn_id,
        "turn_uid": state.get("_current_turn_uid"),
    }


def clear_pending_plan(state: dict[str, Any]) -> None:
    state.pop("_pending_plan", None)


def _plan_text_matches_sha256(pending_plan: dict[str, Any]) -> bool:
    """Validate the durable plan payload, not its disposable display file."""
    text = pending_plan.get("text")
    expected = str(pending_plan.get("sha256") or "").strip()
    if not isinstance(text, str) or not text.strip() or not expected:
        return False
    actual = hashlib.sha256((text.strip() + "\n").encode("utf-8")).hexdigest()
    return actual == expected


def pending_plan_approval_error(state: dict[str, Any]) -> str:
    pending_plan = state.get("_pending_plan")
    if not isinstance(pending_plan, dict):
        return "No pending plan is available to execute."
    if not _plan_text_matches_sha256(pending_plan):
        return (
            "The saved plan is incomplete or changed after it was presented. "
            "Ask me to write the plan again before executing it."
        )
    return ""


def approve_pending_plan(state: dict[str, Any]) -> bool:
    if pending_plan_approval_error(state):
        return False
    continuation_uid, continuation_token = state.get("_current_turn_uid"), state.get("_turn_token")
    if not continuation_uid or not continuation_token:
        return False
    pending_plan = state["_pending_plan"]
    state["_approved_plan"] = {
        "text": str(pending_plan.get("text") or "").strip(),
        "sha256": str(pending_plan.get("sha256") or "").strip(),
        "turn_id": pending_plan.get("turn_id"),
        "continuation_uid": continuation_uid,
        "continuation_token": continuation_token,
    }
    turn_id = pending_plan.get("turn_id")
    if isinstance(turn_id, int):
        finalize_turn(
            state,
            turn_id=turn_id,
            status="completed",
            updated_at=_now_utc(),
            assistant_text=str(pending_plan.get("text") or ""),
        )
    state.pop("_pending_plan", None)
    return True
