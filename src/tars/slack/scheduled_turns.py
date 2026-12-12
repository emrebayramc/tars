from __future__ import annotations

import json
import threading
import uuid
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

RECOVERABLE_JOB_STATUSES = frozenset({"running", "awaiting_approval", "recovery_pending"})


def _utc_now() -> datetime:
    return datetime.now(UTC)


def utc_iso(value: datetime | None) -> str:
    if value is None:
        return ""
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def parse_utc_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    return datetime.fromisoformat(text).astimezone(UTC)


@dataclass(frozen=True)
class ParsedScheduleRequest:
    task_text: str
    timezone_name: str
    run_at_utc: datetime


@dataclass(frozen=True)
class ScheduledTurn:
    id: str
    created_at_utc: datetime
    run_at_utc: datetime
    timezone_name: str
    team_id: str
    channel_id: str
    thread_ts: str
    user_id: str
    session_id: str
    original_request: str
    resolved_task_text: str
    status: str
    started_at_utc: datetime | None = None
    finished_at_utc: datetime | None = None
    last_error: str = ""
    approval_turn_uid: str | None = None

    def to_dict(self) -> dict[str, object]:
        payload = asdict(self)
        payload["created_at_utc"] = utc_iso(self.created_at_utc)
        payload["run_at_utc"] = utc_iso(self.run_at_utc)
        payload["started_at_utc"] = utc_iso(self.started_at_utc)
        payload["finished_at_utc"] = utc_iso(self.finished_at_utc)
        return payload

    @classmethod
    def from_dict(cls, payload: dict[str, object]) -> ScheduledTurn:
        return cls(
            id=str(payload.get("id") or ""),
            created_at_utc=parse_utc_iso(str(payload.get("created_at_utc") or "")) or _utc_now(),
            run_at_utc=parse_utc_iso(str(payload.get("run_at_utc") or "")) or _utc_now(),
            timezone_name=str(payload.get("timezone_name") or "UTC"),
            team_id=str(payload.get("team_id") or ""),
            channel_id=str(payload.get("channel_id") or ""),
            thread_ts=str(payload.get("thread_ts") or ""),
            user_id=str(payload.get("user_id") or ""),
            session_id=str(payload.get("session_id") or ""),
            original_request=str(payload.get("original_request") or ""),
            resolved_task_text=str(payload.get("resolved_task_text") or ""),
            status=str(payload.get("status") or "pending"),
            started_at_utc=parse_utc_iso(str(payload.get("started_at_utc") or "")),
            finished_at_utc=parse_utc_iso(str(payload.get("finished_at_utc") or "")),
            last_error=str(payload.get("last_error") or ""),
            approval_turn_uid=str(payload.get("approval_turn_uid") or "") or None,
        )


SCHEDULE_USAGE = (
    "Usage: `schedule HH:MM <IANA-timezone> <task>`, "
    "e.g. `schedule 09:30 Europe/Istanbul run the nightly report`."
)


def parse_schedule_command(
    text: str,
    *,
    now_utc: datetime | None = None,
) -> ParsedScheduleRequest | None:
    """Parse the `schedule HH:MM <IANA-timezone> <task>` Slack command.

    Returns None when the message is not a schedule command and raises ValueError
    with usage guidance when it is one but malformed.
    """
    parts = (text or "").split(None, 3)
    if not parts or parts[0].lower() != "schedule":
        return None
    if len(parts) < 4:
        raise ValueError(SCHEDULE_USAGE)
    _, clock, tz_name, task = parts
    hour_text, sep, minute_text = clock.partition(":")
    if not (sep and hour_text.isdigit() and len(minute_text) == 2 and minute_text.isdigit()):
        raise ValueError(f"Invalid time {clock!r}. {SCHEDULE_USAGE}")
    hour, minute = int(hour_text), int(minute_text)
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"Invalid time {clock!r}. {SCHEDULE_USAGE}")
    try:
        tz = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError, IsADirectoryError) as exc:
        raise ValueError(f"Unknown IANA timezone {tz_name!r}. {SCHEDULE_USAGE}") from exc

    now = (now_utc or _utc_now()).astimezone(UTC)
    local_now = now.astimezone(tz)
    scheduled_local = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if scheduled_local <= local_now:
        scheduled_local = scheduled_local + timedelta(days=1)

    return ParsedScheduleRequest(
        task_text=task.strip(),
        timezone_name=str(tz.key),
        run_at_utc=scheduled_local.astimezone(UTC),
    )


class ScheduledTurnStore:
    def __init__(self, *, path: Path):
        self._path = path
        self._lock = threading.Lock()
        self._jobs = self._load()

    def create(
        self,
        *,
        team_id: str,
        channel_id: str,
        thread_ts: str,
        user_id: str,
        session_id: str,
        original_request: str,
        resolved_task_text: str,
        run_at_utc: datetime,
        timezone_name: str,
    ) -> ScheduledTurn:
        with self._lock:
            job = ScheduledTurn(
                id=f"sch_{uuid.uuid4().hex[:10]}",
                created_at_utc=_utc_now(),
                run_at_utc=run_at_utc.astimezone(UTC),
                timezone_name=timezone_name,
                team_id=team_id,
                channel_id=channel_id,
                thread_ts=thread_ts,
                user_id=user_id,
                session_id=session_id,
                original_request=original_request,
                resolved_task_text=resolved_task_text,
                status="pending",
            )
            self._jobs[job.id] = job
            self._save_locked()
            return job

    def list_jobs(
        self,
        *,
        team_id: str,
        channel_id: str,
        thread_ts: str,
        user_id: str | None = None,
        limit: int = 10,
    ) -> list[ScheduledTurn]:
        with self._lock:
            jobs = [
                job
                for job in self._jobs.values()
                if job.team_id == team_id
                and job.channel_id == channel_id
                and job.thread_ts == thread_ts
                and (user_id is None or job.user_id == user_id)
            ]
        jobs.sort(key=lambda job: (job.run_at_utc, job.created_at_utc))
        return jobs[: max(limit, 1)]

    def get(self, job_id: str) -> ScheduledTurn | None:
        with self._lock:
            return self._jobs.get(job_id)

    def waiting_for_approval(self, session_id: str, turn_uid: str | None) -> ScheduledTurn | None:
        if not turn_uid:
            return None
        with self._lock:
            return next((
                job for job in self._jobs.values()
                if job.status in RECOVERABLE_JOB_STATUSES and job.session_id == session_id
                and job.approval_turn_uid == turn_uid
            ), None)

    def await_approval(self, job_id: str, turn_uid: str) -> None:
        with self._lock:
            job = self._jobs[job_id]
            if job.status not in RECOVERABLE_JOB_STATUSES:
                raise RuntimeError("This scheduled job cannot await tool approval")
            if job.status == "awaiting_approval" and job.approval_turn_uid == turn_uid:
                return
            updated = replace(
                job, status="awaiting_approval", approval_turn_uid=turn_uid, last_error="",
            )
            self._save_result_locked(job, updated)

    def cancel(
        self,
        *,
        job_id: str,
        team_id: str | None = None,
        channel_id: str | None = None,
        thread_ts: str | None = None,
        user_id: str | None = None,
    ) -> ScheduledTurn | None:
        with self._lock:
            existing = self._jobs.get(job_id)
            if existing is None:
                return None
            if team_id is not None and existing.team_id != team_id:
                return None
            if channel_id is not None and existing.channel_id != channel_id:
                return None
            if thread_ts is not None and existing.thread_ts != thread_ts:
                return None
            if user_id is not None and existing.user_id != user_id:
                return None
            if existing.status != "pending":
                return existing
            updated = replace(existing, status="cancelled", finished_at_utc=_utc_now())
            self._jobs[job_id] = updated
            self._save_locked()
            return updated

    def claim_due(self, *, now_utc: datetime | None = None, limit: int = 3) -> list[ScheduledTurn]:
        now = (now_utc or _utc_now()).astimezone(UTC)
        due: list[ScheduledTurn] = []
        with self._lock:
            candidates = sorted(
                self._jobs.values(),
                key=lambda job: (job.run_at_utc, job.created_at_utc),
            )
            for job in candidates:
                if len(due) >= max(limit, 1):
                    break
                if job.status != "pending" or job.run_at_utc > now:
                    continue
                claimed = replace(job, status="running", started_at_utc=now)
                self._jobs[job.id] = claimed
                due.append(claimed)
            if due:
                self._save_locked()
        return due

    def mark_finished(self, *, job_id: str, status: str, error: str = "") -> ScheduledTurn | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            updated = replace(
                job, status=status, finished_at_utc=_utc_now(), last_error=error, approval_turn_uid=None,
            )
            self._save_result_locked(job, updated)
            return updated

    def _save_result_locked(self, job: ScheduledTurn, updated: ScheduledTurn) -> None:
        self._jobs[job.id] = updated
        try:
            self._save_locked()
        except OSError:
            # The on-disk job still has its prior status. Retry from the saved
            # Slack turn on thread access, without executing the job again.
            self._jobs[job.id] = replace(
                job, status="recovery_pending",
                last_error="Could not save the scheduled result; reconciliation is pending.",
            )
            raise

    def recoverable_jobs(self) -> list[ScheduledTurn]:
        with self._lock:
            return [job for job in self._jobs.values() if job.status in RECOVERABLE_JOB_STATUSES]

    def recovery_pending_jobs(
        self, *, team_id: str, channel_id: str, thread_ts: str,
    ) -> list[ScheduledTurn]:
        with self._lock:
            return [
                job for job in self._jobs.values()
                if job.status == "recovery_pending"
                and (job.team_id, job.channel_id, job.thread_ts) == (team_id, channel_id, thread_ts)
            ]

    def mark_recovery_pending(self, job_id: str, error: str) -> None:
        with self._lock:
            job = self._jobs[job_id]
            updated = replace(job, status="recovery_pending", last_error=error)
            if updated != job:
                self._jobs[job_id] = updated
                self._save_locked()

    def _load(self) -> dict[str, ScheduledTurn]:
        if not self._path.is_file():
            return {}
        raw = json.loads(self._path.read_text(encoding="utf-8"))
        items = raw.get("jobs", {}) if isinstance(raw, dict) else {}
        if not isinstance(items, dict):
            return {}
        out: dict[str, ScheduledTurn] = {}
        for key, value in items.items():
            if not isinstance(value, dict):
                continue
            job = ScheduledTurn.from_dict(value)
            if job.id:
                out[job.id] = job
            elif key:
                out[str(key)] = job
        return out

    def _save_locked(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"jobs": {job_id: job.to_dict() for job_id, job in self._jobs.items()}}
        tmp = self._path.with_suffix(self._path.suffix + f".{uuid.uuid4().hex}.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self._path)
