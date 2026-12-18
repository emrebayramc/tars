from __future__ import annotations

import json
import re
import shlex
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from tars.agentic.evidence.invocation_outcome import reported_failure
from tars.agentic.evidence.invocation_output import archive_invocation_output, credential_redacted_output

_URL_RE = re.compile(r"https?://[^\s'\"`]+", re.IGNORECASE)
_ASSIGNMENT_HEAD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
_NETWORK_COMMANDS = frozenset({
    "curl", "wget", "http", "https", "httpie", "invoke-webrequest",
    "invoke-restmethod",
})
_CURL_WORD = re.compile(r"(?<![\w.-])curl(?:\.exe)?(?![\w.-])", re.IGNORECASE)
_NETWORK_CMD_WORD_RE = re.compile(
    r"(?<![\w.-])(?:curl|wget|httpie|invoke-webrequest|invoke-restmethod|"
    r"https?(?!://))(?:\.exe)?(?![\w./-])",
    re.IGNORECASE,
)
_COMMAND_WRAPPERS = frozenset({
    "env", "sudo", "timeout", "nice", "nohup", "time",
    "command", "exec", "stdbuf", "setsid", "ionice", "chrt",
})
_WRAPPER_VALUE_OPTS = frozenset({
    "-u", "-C", "-S", "-g", "-k", "-s", "-n", "-i", "-o", "-e",
    "--unset", "--chdir", "--user", "--group", "--kill-after", "--signal",
})
_SHELL_WRAPPERS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "pwsh", "powershell"})
_SHELL_CMD_OPTS = frozenset({"-c", "-lc", "-cl", "-command", "/c"})
_CMD_SUBST_RE = re.compile(r"\$\(([^()]+)\)")
_CURL_SHORT_CREDENTIAL = re.compile(r"-[#012346aBfgGiIjJklLMnNOpqRsSvVZ]*([buU])")
_CURL_AUTH_OPTIONS = {"--user", "--proxy-user", "--oauth2-bearer"}
_SENSITIVE_SHELL_VAR_RE = re.compile(
    r"\$\{?(?:env:)?(?:"
    r"(?:KEY|PASS|PAT|AUTH|CREDS?)"
    r"|(?:[A-Za-z_][A-Za-z0-9_]*_)?(?:"
    r"(?:API|ACCESS|SECRET|PRIVATE|SIGNING|CLIENT|AUTH|OPENAI|AZURE|ANTHROPIC|"
    r"AWS|GCP|STRIPE|GITHUB|GH|SESSION|ENCRYPTION|MASTER|HMAC)_?KEY"
    r"|(?:GH|GITHUB|AZURE|ADO|NPM|GITLAB|PERSONAL)_PAT"
    r"|(?:DB|PG|POSTGRES|MYSQL|REDIS|SMTP|MAIL|PROXY|USER|ADMIN|ROOT|APP|SUDO|LOGIN|AUTH)_PASS"
    r"|AUTH(?:ORIZATION)?_HEADER|AUTH_?TOKEN|CREDS?"
    r")(?:_[A-Za-z0-9_]*)?"
    r"|[A-Za-z_][A-Za-z0-9_]*(?:TOKEN|SECRET|PASSWORD|PASSWD|PASSPHRASE|"
    r"COOKIE|BEARER|CREDENTIAL|APIKEY|AUTHORIZATION)[A-Za-z0-9_]*"
    r"|(?:TOKEN|SECRET|PASSWORD|PASSWD|PASSPHRASE|COOKIE|BEARER|CREDENTIAL|"
    r"APIKEY|AUTHORIZATION)[A-Za-z0-9_]*"
    r")\}?(?![A-Za-z0-9_])",
    re.IGNORECASE,
)
_SECRET_FILE_REF_RE = re.compile(
    r"(?:^|[\s/'\"=<`\\])(?:\.env(?!\.(?:example|sample|template)\b)(?:\.[^\s'\");&|]+)?|"
    r"\.keys|\.secrets|\.netrc|credentials(?:\.[A-Za-z0-9]+)?)(?:$|[\s'\"`);&|])",
    re.IGNORECASE,
)
_CREDENTIAL_CMD_SUBST_RE = re.compile(
    r"\$\([^)]*\b(?:gh\s+auth\s+token|get-access-token|get-login-password|"
    r"find-generic-password|find-internet-password|op\s+read|pass\s+show)\b",
    re.IGNORECASE,
)
_LINE_NETWORK_CMD_RE = re.compile(
    r"(?:^|[;&|(])\s*(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*"
    r"(?:(?:env|sudo|timeout\s+\S+|nice|nohup|time|command|exec)\s+(?:--\s+)?)*"
    r"(?:[^\s'\";&|]*[/\\])?"
    r"(?:curl|wget|httpie|invoke-webrequest|invoke-restmethod|https?(?!://))"
    r"(?:\.exe)?(?=$|[\s;&|)])",
    re.IGNORECASE,
)


def _shell_segments(command: str, *, separators: str = ";&|\n") -> list[tuple[list[str], str]]:
    """Tokenize top-level commands with their following control operator."""
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=separators)
        lexer.whitespace_split = True
        lexer.whitespace = " \t\r"
        lexer.commenters = ""
        tokens = list(lexer)
    except ValueError:
        return []
    segments: list[tuple[list[str], str]] = []
    segment: list[str] = []
    for token in [*tokens, ";"]:
        if token and all(char in separators for char in token):
            if segment:
                segments.append((segment, token))
            segment = []
        else:
            segment.append(token)
    return segments


def _command_head(segment: list[str]) -> int:
    head = 0
    while head < len(segment) and _ASSIGNMENT_HEAD_RE.match(segment[head]):
        head += 1
    return head


def curl_credential_source(command: str) -> str | None:
    """Conservatively recognize credential options in direct or wrapped curl calls."""
    command = command.replace("\\\r\n", "").replace("\\\n", "")
    if not _CURL_WORD.search(command):
        return None
    pending = [command]
    seen: set[str] = set()
    while pending:
        source = pending.pop()
        if source in seen:
            continue
        seen.add(source)
        for segment, _ in _shell_segments(source, separators=";&|()\n"):
            after_curl = False
            for arg in segment:
                if arg == "--":
                    after_curl = False
                elif arg.rsplit("/", 1)[-1].lower() in {"curl", "curl.exe"}:
                    # The executable can appear after a wrapper and its options.
                    after_curl = True
                elif after_curl:
                    option = arg.partition("=")[0]
                    short = _CURL_SHORT_CREDENTIAL.match(arg)
                    if option == "--cookie" or (short and short[1] == "b"):
                        return "inline_cookie_header"
                    if option in _CURL_AUTH_OPTIONS or short:
                        return "inline_authorization_header"
                if len(arg) < len(source) and any(ch.isspace() for ch in arg) and _CURL_WORD.search(arg):
                    pending.append(arg)
    return None


def _external_command_segment(command: str) -> list[str]:
    """Use the Shell exit status only when it belongs to the HTTP command."""
    segments = _shell_segments(command.partition("<<")[0])
    if not segments:
        return []
    for prefix, operator in segments[:-1]:
        if operator not in {";", "\n"} or _command_head(prefix) != len(prefix):
            return []
    segment, operator = segments[-1]
    head = _command_head(segment)
    if (operator not in {";", "\n"} or head >= len(segment)
            or segment[head].lower() not in _NETWORK_COMMANDS):
        return []
    return segment[head:]

_RECEIPT_TEXT_LIMIT = 1200
_SHELL_RECEIPT_PREFIX = "\x1eTARS_SHELL_RECEIPT\n"


def _safe_endpoint(command: str) -> str:
    """Extract URL metadata without treating regex fragments as endpoint literals."""
    for match in _URL_RE.finditer(command):
        candidate = match.group(0).rstrip(".,;:)}")
        # Remove enclosing punctuation, but keep the closing bracket of an IPv6 host.
        while candidate.endswith("]") and candidate.count("]") > candidate.count("["):
            candidate = candidate[:-1]
        if "\\" in candidate or "^" in candidate:
            continue
        try:
            parsed = urlsplit(candidate)
            hostname = parsed.hostname
            port = parsed.port
        except ValueError:
            # Invalid URL/port metadata is not a failure of the completed Shell command.
            continue
        if not parsed.scheme or not hostname:
            continue
        if ":" in hostname:
            netloc = f"[{hostname}]"
        elif re.fullmatch(r"[\w.-]+", hostname):
            netloc = hostname
        else:
            continue
        if port is not None:
            netloc = f"{netloc}:{port}"
        return urlunsplit((parsed.scheme, netloc, parsed.path, "", ""))
    return ""


def _request_endpoint(arguments: list[str]) -> str:
    urls = [
        token for token in arguments[1:]
        if token.lower().startswith(("http://", "https://"))
        and not any(char.isspace() for char in token)
    ]
    return _safe_endpoint(urls[0]) if len(urls) == 1 else ""


def _literal_method(value: str) -> str:
    return value.upper() if re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", value) else "UNKNOWN"


def _request_shape(arguments: list[str]) -> tuple[str, bool]:
    executable = arguments[0].lower()
    method = "GET"
    explicit_method = ""
    has_body = False
    head = False
    get = False
    skip_value = False
    for index, token in enumerate(arguments[1:], start=1):
        if skip_value:
            skip_value = False
            continue
        lowered = token.lower()
        if token in {"-H", "-A", "-u", "-b", "-e", "-o", "-w"} or lowered in {
            "--header", "--user-agent", "--user", "--cookie", "--referer",
            "--output", "--write-out", "--url",
        }:
            skip_value = True
        elif token == "-X" or lowered in {"--request", "--method"} or (
            executable.startswith("invoke-") and lowered == "-method"
        ):
            explicit_method = (
                _literal_method(arguments[index + 1])
                if index + 1 < len(arguments) else "UNKNOWN"
            )
            skip_value = True
        elif lowered.startswith("--request=") or lowered.startswith("--method="):
            explicit_method = _literal_method(token.split("=", 1)[1])
        elif token.startswith("-X") and len(token) > 2:
            explicit_method = _literal_method(token[2:])
        elif token in {"-d", "-F", "-T"} or (
            token.startswith(("-d", "-F", "-T")) and len(token) > 2
        ) or lowered in {
            "--data", "--data-raw", "--data-binary", "--data-urlencode",
            "--json", "--form", "--upload-file", "--post-data", "--post-file",
        }:
            has_body = True
            method = "PUT" if token.startswith("-T") or lowered == "--upload-file" else "POST"
            skip_value = token in {"-d", "-F", "-T"} or token.startswith("--")
        elif lowered.startswith(("--data=", "--data-raw=", "--data-binary=",
                                 "--data-urlencode=", "--json=", "--form=",
                                 "--upload-file=", "--post-data=", "--post-file=")):
            has_body = True
            method = "PUT" if lowered.startswith("--upload-file=") else "POST"
        elif (token == "-I" or lowered == "--head") and executable == "curl":
            head = True
        elif (token == "-G" or lowered == "--get") and executable == "curl":
            get = True
        elif index == 1 and executable in {"http", "https", "httpie"} and token.upper() in {
            "GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS",
        }:
            explicit_method = token.upper()
    return explicit_method or ("HEAD" if head else "GET" if get else method), (
        has_body and not (head or get)
    )


def _exe_basename(token: str) -> str:
    return token.rsplit("/", 1)[-1].rsplit("\\", 1)[-1].lower().removesuffix(".exe")


def _strip_heredoc_bodies(command: str) -> list[str]:
    kept: list[str] = []
    terminator: str | None = None
    for raw_line in command.splitlines():
        if terminator is not None:
            if raw_line.strip() == terminator:
                terminator = None
            continue
        stripped = raw_line.lstrip()
        if stripped.startswith("#"):
            continue
        kept.append(raw_line)
        hd = re.search(r"<<-?\s*['\"]?([A-Za-z_][A-Za-z0-9_]*)['\"]?", raw_line)
        if hd and "<<<" not in raw_line[: hd.start() + 3]:
            terminator = hd.group(1)
    return kept


def _segment_network_check(segment: list[str], pending: list[str]) -> bool:
    idx = _command_head(segment)
    while idx < len(segment):
        exe = _exe_basename(segment[idx])
        if exe in _NETWORK_COMMANDS:
            return True
        if exe in _SHELL_WRAPPERS:
            idx += 1
            while idx < len(segment):
                if segment[idx].lower() in _SHELL_CMD_OPTS and idx + 1 < len(segment):
                    pending.append(segment[idx + 1])
                    break
                idx += 1
            return False
        if exe in _COMMAND_WRAPPERS:
            wrapper = exe
            idx += 1
            while idx < len(segment):
                tok = segment[idx]
                if tok == "--":
                    idx += 1
                    break
                if wrapper == "env" and _ASSIGNMENT_HEAD_RE.match(tok):
                    idx += 1
                    continue
                if tok in _WRAPPER_VALUE_OPTS:
                    idx += 2
                    continue
                if tok.startswith("-"):
                    idx += 1
                    continue
                break
            if wrapper == "timeout" and idx < len(segment):
                # Skip the duration operand and an optional trailing `--`.
                idx += 1
                if idx < len(segment) and segment[idx] == "--":
                    idx += 1
            continue
        return False
    return False


def _has_network_command(command: str) -> bool:
    if not _NETWORK_CMD_WORD_RE.search(command):
        return False
    pending = ["\n".join(_strip_heredoc_bodies(command))]
    seen: set[str] = set()
    while pending:
        source = pending.pop()
        if source in seen:
            continue
        seen.add(source)
        for match in _CMD_SUBST_RE.finditer(source):
            inner = match.group(1)
            if _NETWORK_CMD_WORD_RE.search(inner):
                pending.append(inner)
        segments = _shell_segments(source, separators=";&|()\n")
        if not segments:
            if any(_LINE_NETWORK_CMD_RE.search(line) for line in source.splitlines()):
                return True
            continue
        for segment, _ in segments:
            if _segment_network_check(segment, pending):
                return True
    return False


def _credential_source(command: str, *, external: bool = False) -> str:
    lowered = command.lower()
    if "cookie:" in lowered or "--cookie" in lowered:
        return "inline_cookie_header"
    if "authorization:" in lowered or "bearer " in lowered:
        return "inline_authorization_header"
    if source := curl_credential_source(command):
        return source
    if (external or _has_network_command(command)) and "$" in command:
        return "environment_or_shell_reference"
    if (
        _SENSITIVE_SHELL_VAR_RE.search(command)
        or _SECRET_FILE_REF_RE.search(command)
        or _CREDENTIAL_CMD_SUBST_RE.search(command)
    ):
        return "environment_or_shell_reference"
    return "none_detected"


def _safe_receipt_text(value: str) -> str:
    """Return a bounded diagnostic excerpt without common credential values."""
    value = credential_redacted_output(value).strip()
    if len(value) <= _RECEIPT_TEXT_LIMIT:
        return value
    head = _RECEIPT_TEXT_LIMIT // 2
    tail = _RECEIPT_TEXT_LIMIT - head - 1
    return value[:head].rstrip() + "…" + value[-tail:].lstrip()


def _shell_receipt_parts(output: str) -> tuple[dict[str, Any], str, str]:
    """Parse TARS Shell rendering into status plus separately bounded diagnostics."""
    output = output or ""
    is_shell_receipt = output.startswith(_SHELL_RECEIPT_PREFIX)
    if is_shell_receipt:
        output = output[len(_SHELL_RECEIPT_PREFIX) :]
    if is_shell_receipt and output.startswith("CANCELLED:"):
        return {"state": "cancelled", "code": None}, "", output
    timeout_match = re.match(r"TIMEOUT: ([^\n]+)", output) if is_shell_receipt else None
    if timeout_match:
        stdout = ""
        stderr = timeout_match.group(1)
        if "partial stdout:\n" in output:
            stdout = output.split("partial stdout:\n", 1)[1].split("\n\npartial stderr:\n", 1)[0]
        if "\n\npartial stderr:\n" in output:
            stderr += "\n" + output.split("\n\npartial stderr:\n", 1)[1]
        return {"state": "timed_out", "code": None}, stdout, stderr

    exit_match = re.match(r"Exit code: (-?\d+)(?:\n\n|\n)?", output) if is_shell_receipt else None
    if exit_match:
        body = output[exit_match.end() :]
        stdout = ""
        stderr = ""
        if body.startswith("stdout:\n"):
            body = body[len("stdout:\n") :]
            stdout, separator, tail = body.partition("\n\nstderr:\n")
            if separator:
                stderr = tail
        elif body.startswith("stderr:\n"):
            stderr = body[len("stderr:\n") :]
        else:
            stderr = body
        return {"state": "exited", "code": int(exit_match.group(1))}, stdout, stderr

    if is_shell_receipt and (output.startswith("ERROR:") or output.startswith("BLOCKED:")):
        return {"state": "unknown", "code": None}, "", output
    if output.startswith("(no stdout)\nstderr:\n"):
        return {"state": "exited", "code": 0}, "", output.split("stderr:\n", 1)[1]
    return {"state": "exited", "code": 0}, output, ""


def redacted_invocation_arguments(
    fn_args: dict[str, Any], evidence: dict[str, Any]
) -> dict[str, Any]:
    """Replace completed external command text with its safe structured equivalent."""
    redacted = dict(fn_args)
    if isinstance(redacted.get("command"), str):
        label = ("credential-bearing shell command" if evidence["endpoint"] == "local shell command"
                 else "external invocation")
        redacted["command"] = (
            f"{evidence['request_shape']['method']} {evidence['endpoint']} "
            f"[redacted {label}; use rehydrated evidence]"
        )
    return redacted


def redacted_invocation_output(evidence: dict[str, Any]) -> str:
    """Return the credential-safe completion receipt for an external invocation."""
    status = evidence.get("exit_status") if isinstance(evidence.get("exit_status"), dict) else {}
    status_text = str(status.get("state") or "unknown")
    code = status.get("code")
    code_text = "" if code is None else f":{code}"
    elapsed = evidence.get("elapsed_seconds")
    elapsed_text = f" elapsed_seconds={elapsed}" if isinstance(elapsed, int | float) else ""
    failure = evidence.get("reported_failure")
    failure_prefix = "ERROR: " if failure else ""
    subject = ("Shell output" if evidence.get("endpoint") == "local shell command"
               else "External invocation output")
    return (
        failure_prefix + f"{subject} omitted for credential safety; "
        f"use structured invocation evidence.{elapsed_text} exit_status={status_text}{code_text}.\n"
        + json.dumps(evidence, ensure_ascii=False, sort_keys=True)
    )


def _parse_redacted_invocation_output(output: str) -> dict[str, Any] | None:
    prefixes = ("External invocation output omitted for credential safety;",
                "Shell output omitted for credential safety;")
    if output.startswith("ERROR: "):
        output = output[len("ERROR: ") :]
    if not output.startswith(prefixes) or "\n" not in output:
        return None
    try:
        parsed = json.loads(output.split("\n", 1)[1])
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def record_external_invocation_evidence(
    state: dict[str, Any],
    *,
    source_call_id: str,
    fn_name: str,
    fn_args: dict[str, Any],
    output: str,
    elapsed_seconds: float | None = None,
    started: bool = True,
    cwd: str | None = None,
) -> dict[str, Any] | None:
    """Persist a credential-safe lifecycle receipt for external Shell invocations."""
    if fn_name != "Shell":
        return None
    existing = state.get("_external_invocation_evidence_by_source_call", {}).get(source_call_id)
    if isinstance(existing, dict):
        return existing
    remote_execution = (state.get("_shell_execution_by_source_call") or {}).get(source_call_id)
    if _parse_redacted_invocation_output(output) is not None:
        return None
    command = fn_args.get("command")
    if not isinstance(command, str):
        return None
    external_command = _external_command_segment(command)
    external = bool(external_command)
    endpoint = _request_endpoint(external_command) if external else ""
    credential_source = _credential_source(command, external=external)
    if not (external or credential_source != "none_detected"):
        return None
    endpoint = endpoint or ("external endpoint unavailable" if external else "local shell command")
    method, has_body = _request_shape(external_command) if external else ("SHELL", False)
    not_executed = (isinstance(remote_execution, dict)
                    and remote_execution.get("state") == "not_executed")
    evidence: dict[str, Any] = {
        "source_call_id": source_call_id,
        "tool": fn_name,
        "endpoint": endpoint,
        "profile": "shell",
        "request_shape": {
            "method": method,
            "has_body": has_body,
        },
        "credential_source": credential_source,
    }
    exit_status, stdout, stderr = _shell_receipt_parts(output)
    if isinstance(remote_execution, dict):
        exit_status = {"state": remote_execution["state"], "code": remote_execution["code"]}
    evidence.update(
        {
            "started": started and not not_executed,
            "exit_status": (
                exit_status if started or not_executed
                else {"state": "unknown", "code": None}
            ),
            "elapsed_seconds": round(max(0.0, elapsed_seconds or 0.0), 3),
        }
    )
    failure = reported_failure(stdout) or reported_failure(stderr)
    if failure:
        evidence["reported_failure"] = failure
    evidence["stdout_excerpt"] = _safe_receipt_text(stdout)
    evidence["stderr_excerpt"] = _safe_receipt_text(stderr)
    if len(credential_redacted_output(stdout).strip()) > _RECEIPT_TEXT_LIMIT:
        evidence["stdout_truncated"] = True
    if len(credential_redacted_output(stderr).strip()) > _RECEIPT_TEXT_LIMIT:
        evidence["stderr_truncated"] = True
    if isinstance(remote_execution, dict) and remote_execution.get("output_truncated"):
        evidence["stdout_truncated"] = True
    archive_invocation_output(state, source_call_id=source_call_id, output=output, cwd=cwd)
    state.setdefault("_external_invocation_evidence_by_source_call", {})[source_call_id] = evidence
    return evidence


def prepare_correction_invocation_evidence(state: dict[str, Any]) -> list[dict[str, Any]]:
    """Resolve only classifier-linked source calls for a correction turn."""
    state.pop("_correction_invocation_evidence", None)
    transition = state.get("_conversation_transition")
    if not isinstance(transition, dict) or transition.get("last_transition") != "correction":
        return []
    index = state.get("_external_invocation_evidence_by_source_call")
    refs = transition.get("supporting_evidence_refs")
    if not isinstance(index, dict) or not isinstance(refs, list):
        return []
    selected = [
        index[call_id]
        for ref in refs
        if isinstance(ref, str)
        for call_id in [ref.strip()]
        if call_id and isinstance(index.get(call_id), dict)
    ]
    if selected:
        state["_correction_invocation_evidence"] = selected
    return selected


def format_correction_invocation_evidence(state: dict[str, Any]) -> str:
    evidence = state.get("_correction_invocation_evidence")
    if not isinstance(evidence, list) or not evidence:
        return ""
    return (
        "[REHYDRATED EXTERNAL INVOCATION EVIDENCE — inspect process status and reported failure; "
        "credentials are intentionally not included]\n"
        + json.dumps(evidence, ensure_ascii=False, sort_keys=True)
    )
