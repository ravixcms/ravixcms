"""پاک‌سازی متن گزارش‌ها: مقدارهای سرّی (SECRET_KEY، رمز دیتابیس، کلیدهای رمزنگاری/امضا، متغیرهای محیطی حساس) و کلید خصوصی PEM حذف می‌شوند."""
from django.utils.translation import gettext
import os
import re

from django.conf import settings

PEM = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)", re.S)
SENSITIVE_ENV = re.compile(r"(KEY|SECRET|PASSWORD|PASSWD|TOKEN|CREDENTIAL|DATABASE_URL)", re.I)
URL_FIELD = re.compile(r"[^@\s]+")
URL_CREDENTIAL_PREFIX = re.compile(r"(?<!\w)\w+://[^:/\s@]+:")


def _secret_values() -> list[str]:
    vals = {str(getattr(settings, "SECRET_KEY", "") or "")}
    vals.update(str(k) for k in getattr(settings, "RAVIX_SECRETS_KEYS", []) or [])
    vals.add(str(getattr(settings, "RAVIX_REGISTRY_SIGNING_KEY", "") or ""))
    for db in getattr(settings, "DATABASES", {}).values():
        vals.add(str(db.get("PASSWORD") or ""))
    for name, value in os.environ.items():
        if SENSITIVE_ENV.search(name):
            vals.add(value)
    return sorted((v for v in vals if len(v) >= 6), key=len, reverse=True)


def _redact_url_credentials(text: str) -> str:
    pieces = []
    offset = 0
    for match in URL_FIELD.finditer(text):
        end = match.end()
        if end == len(text) or text[end] != "@":
            continue
        field = match.group()
        prefix = URL_CREDENTIAL_PREFIX.search(field)
        if prefix and prefix.end() < len(field):
            pieces.append(text[offset:match.start() + prefix.end()])
            pieces.append("***")
            offset = end
    if not pieces:
        return text
    pieces.append(text[offset:])
    return "".join(pieces)


def sanitize(text, limit: int = 4000) -> str:
    text = str(text or "")
    text = PEM.sub(gettext("[private key removed]"), text)
    text = _redact_url_credentials(text)
    for secret in _secret_values():
        text = text.replace(secret, "***")
    if len(text) > limit:
        text = (gettext("%(text)s\n… (truncated)") % {"text": text[:limit]})
    return text


_EXCEPTION_SUFFIXES = ("Error", "Exception", "Exit", "Interrupt", "Warning", "Failed")
_ERROR_HEAD = re.compile(r"[A-Za-z_][\w.]*")
_ERROR_PART = re.compile(r"[A-Za-z_]\w*")


def _is_error_line(line: str) -> bool:
    head = _ERROR_HEAD.match(line)
    if not head:
        return False
    tail = line[head.end():]
    if tail.startswith(": ") and len(tail) > 2 and not tail[2].isspace():
        return True
    for part in head.group().split("."):
        if part.endswith(_EXCEPTION_SUFFIXES) and _ERROR_PART.fullmatch(part):
            if part not in _EXCEPTION_SUFFIXES:
                return True
    return False


def final_error_line(text) -> str:
    """Find the last diagnostic line, falling back to the last nonempty line."""
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    for line in reversed(lines):
        if not line.startswith(("File ", "Traceback")) and _is_error_line(line):
            return line
    return lines[-1] if lines else ""


def compact(text, limit: int = 1500) -> str:
    """Mask secrets, put the text on one line, then cap the length KEEPING THE END.

    The reason for a failure is its final exception line, so when space is short the middle of the traceback goes, never the end.
    """
    text = sanitize(text, 10**9)
    final = " ".join(final_error_line(text).split())
    body = " ".join(text.split())
    if len(body) <= limit:
        return body
    final = final if len(final) <= limit // 2 else final[: limit // 2 - 1] + "…"
    before = body[: body.rfind(final)].rstrip() if final in body else body
    marker = " … "
    room = max(limit - len(final) - 2 * len(marker), 0)
    head_n = room * 2 // 5
    tail_n = room - head_n
    return body[:head_n] + marker + (before[-tail_n:] if tail_n else "") + marker.rstrip() + " " + final
