import json
import logging
from time import monotonic

import httpx

log = logging.getLogger("outbound_http")

_KNOWN_PATHS = (
    "/chat/completions",
    "/utils/token_counter",
    "/v1/embeddings",
    "/exec",
    "/info",
)
_MCP_METHODS = frozenset({
    "initialize",
    "notifications/initialized",
    "tools/list",
    "tools/call"
})


def outbound_http_hooks(service: str) -> dict:
    async def on_request(request: httpx.Request) -> None:
        operation = "-"
        if service == "mcp" and request.method == "POST":
            try:
                body = json.loads(request.content)
                method = body.get("method") if isinstance(body, dict) else None
                if isinstance(method, str) and method in _MCP_METHODS:
                    operation = method
            except (ValueError, httpx.RequestNotRead):
                pass
        elif service != "mcp":
            operation = next(
                (path for path in _KNOWN_PATHS if request.url.path.endswith(path)), "-"
            )
        request.extensions["outbound_log"] = (operation, monotonic())
        log.info(
            "%s -> %s %s operation=%s", service, request.method, request.url.host, operation
        )

    async def on_response(response: httpx.Response) -> None:
        request = response.request
        operation, started = request.extensions["outbound_log"]
        log.info(
            "%s <- %s %s operation=%s status=%d elapsed_ms=%.0f",
            service, request.method, request.url.host, operation, response.status_code,
            (monotonic() - started) * 1000,
        )

    return {"request": [on_request], "response": [on_response]}
