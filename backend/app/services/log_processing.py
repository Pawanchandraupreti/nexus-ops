import re

_ERROR = re.compile(
    r"\b(error|err|exception|traceback|fatal|critical|panic|oom|out of memory|"
    r"segfault|timed? ?out|refused|failed|failure|caused by)\b|"
    r"^\s*(File \"|at [\w.$]+\(|\.\.\.\s*\d+ more)",
    re.IGNORECASE,
)
_ROUTINE = re.compile(
    r"\b(GET|HEAD)\s+/((health|health/db|ready|live)(\s|\?|$))|"
    r"GET /favicon\.ico|\b(access log|request completed)\b",
    re.IGNORECASE,
)
_SECRET_PATTERNS = [
    (
        re.compile(
            r"(?i)\b([\w.-]*(?:password|passwd|pwd|secret(?:[_-]?access[_-]?key)?|token|api[_-]?key))\b(\s*[:=]\s*)(\"[^\"]*\"|'[^']*'|[^\s,;]+)"
        ),
        r"\1\2[REDACTED]",
    ),
    (
        re.compile(r"(?i)(authorization\s*:\s*(?:bearer|basic)\s+)[A-Za-z0-9._~+/=-]+"),
        r"\1[REDACTED]",
    ),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b"), "[REDACTED_GOOGLE_API_KEY]"),
    (re.compile(r"\bsk-[A-Za-z0-9]{20,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"), "[REDACTED_AWS_KEY]"),
    (
        re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
        "[REDACTED_JWT]",
    ),
    (re.compile(r"(?i)(https?://[^:/\s]+:)[^@/\s]+(@)"), r"\1[REDACTED]\2"),
]


def redact_sensitive_text(value: str) -> str:
    """Mask common credentials in arbitrary provider output before it is returned or stored."""
    for pattern, replacement in _SECRET_PATTERNS:
        value = pattern.sub(replacement, value)
    return value


def sanitize_and_filter_logs(
    raw_logs: bytes | str,
    *,
    max_lines: int = 80,
    max_chars: int = 12_000,
    context_lines: int = 2,
) -> list[str]:
    """Keep diagnostic lines and nearby stack context, masking secrets before return."""
    text = raw_logs.decode("utf-8", errors="replace") if isinstance(raw_logs, bytes) else raw_logs
    lines = [line.strip("\r\x00") for line in text.splitlines()]
    selected: set[int] = set()
    for index, line in enumerate(lines):
        if line.strip() and _ERROR.search(line) and not _ROUTINE.search(line):
            selected.update(
                range(max(0, index - context_lines), min(len(lines), index + context_lines + 1))
            )

    result: list[str] = []
    size = 0
    in_private_key = False
    for index in sorted(selected):
        line = lines[index].strip()
        if not line or _ROUTINE.search(line):
            continue
        if "-----BEGIN " in line and "PRIVATE KEY-----" in line:
            in_private_key = True
            line = "[REDACTED_PRIVATE_KEY_BLOCK]"
        elif in_private_key:
            if "-----END " in line and "PRIVATE KEY-----" in line:
                in_private_key = False
            continue
        line = redact_sensitive_text(line)
        if len(line) > 2000:
            line = line[:2000] + "…[truncated]"
        if size + len(line) > max_chars or len(result) >= max_lines:
            break
        result.append(line)
        size += len(line)
    return result
