import re
import secrets

TRACEPARENT_RE = re.compile(r"^00-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}$")


def child_traceparent(parent: str | None) -> str:
    trace_id = secrets.token_hex(16)
    if parent and TRACEPARENT_RE.match(parent):
        trace_id = parent.split("-")[1]
    return f"00-{trace_id}-{secrets.token_hex(8)}-01"
