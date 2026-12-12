"""Credential syntax shared by runtime archives and analysis projections."""

import re

_NAMES = (
    r"api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|"
    r"password|secret|sessionid|csrftoken|AccountKey|SharedAccessSignature"
)
_FIELD_START = re.compile(
    r"(?im)(?:authorization|cookie|" + _NAMES + r")"
    r"(?:_[A-Za-z0-9_]+|(?-i:(?<=[a-z])[A-Z][A-Za-z0-9_]*))?\b[\"']?[ \t]*[:=]"
)
_OPTION_START = re.compile(
    r"(?im)(?<![\w-])(?:--cookie|--?(?:" + _NAMES + r"|token|credential))(?:=|[ \t]+)"
)
_LABEL_START = re.compile(
    r"(?im)^[ \t]*(?:" + _NAMES + r")\b[ \t]+"
)
_BEARER = re.compile(r"(?i)\bBearer\s+[^\s'\"]+")
_URL_USERINFO = re.compile(r"(?i)(\bhttps?://)[^/?#\s'\"`]+@")
_QUERY_CREDENTIAL = re.compile(
    r"(?i)([?&](?:sig|signature|token|key|access[_-]?token|api[_-]?key|"
    r"x-(?:amz|goog)-(?:credential|signature|security-token))=)[^&#\s'\"`]+"
)
_CONNECTION = re.compile(r"(?i)\b(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|amqps?)://[^\s'\"`]+")
_PRIVATE_KEY = re.compile(
    r"(?ms)^-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?"
    r"(?:^-----END [A-Z0-9 ]*PRIVATE KEY-----[^\n]*$|\Z)"
)


def _value_line_end(text, start):
    """Consume one credential value, including shell quoting and continuations."""
    pos = start
    while pos < len(text):
        if text[pos].isspace():
            pos += 1
        elif text.startswith("\\\r\n", pos):
            pos += 3
        elif text.startswith("\\\n", pos):
            pos += 2
        else:
            break
    quote = None
    while pos < len(text):
        char = text[pos]
        if char == "\\" and quote != "'":
            pos += 3 if text.startswith("\\\r\n", pos) else 2
            continue
        if quote:
            if char == quote:
                quote = None
        elif char in "\"'":
            quote = char
        elif char.isspace():
            break
        pos += 1
    end = text.find("\n", pos)
    return len(text) if end < 0 else end


def _redact_value_lines(text):
    spans = sorted(
        (text.rfind("\n", 0, match.start()) + 1, _value_line_end(text, match.end()))
        for pattern in (_OPTION_START, _FIELD_START, _LABEL_START)
        for match in pattern.finditer(text)
    )
    merged = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    chunks, previous = [], 0
    for start, end in merged:
        chunks.extend((text[previous:start], "[redacted credential-bearing line]"))
        previous = end
    return "".join(chunks) + text[previous:]


def redact_credentials(value: str) -> str:
    value = _PRIVATE_KEY.sub("[redacted private key]", value or "")
    value = _redact_value_lines(value)
    value = _BEARER.sub("Bearer [redacted]", value)
    value = _URL_USERINFO.sub(r"\1[redacted userinfo]@", value)
    value = _QUERY_CREDENTIAL.sub(r"\1[redacted]", value)
    return _CONNECTION.sub("[redacted connection string]", value)
