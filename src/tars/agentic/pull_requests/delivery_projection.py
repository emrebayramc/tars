"""A bounded prompt catalog; full delivery records remain available by page."""

import json

FIELDS = ("holds", "working_context", "counts")
MAX_RECORD_CHARS = 480


def recent_records(assessment, field, limit, *, status=None):
    offset = sum(len(assessment.get(key) or []) for key in FIELDS[:FIELDS.index(field)])
    records = [
        (index + offset, record)
        for index, record in enumerate(assessment.get(field) or [])
        if status is None or record.get("status") == status
    ]
    projected = []
    for index, record in records[-limit:]:
        if len(json.dumps(record, ensure_ascii=False)) <= MAX_RECORD_CHARS:
            projected.append(record)
        else:
            label = str(record.get("case_id") or record.get("name") or "")
            projected.append({
                "label_excerpt": label[:120],
                "label_omitted_chars": max(0, len(label) - 120),
                "status": record.get("status"),
                "scope": record.get("scope", "case") if field == "holds" else None,
                "source_linked": record.get("source_linked", False),
                "record_offset": index,
                "details_omitted": True,
            })
    return projected
