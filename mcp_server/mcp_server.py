import asyncio
import logging
import os
from collections.abc import Iterable
from time import monotonic
from zoneinfo import ZoneInfo

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

from providers import ToolProvider
from providers.github import GitHubProvider
from providers.ical import ICalProvider

log = logging.getLogger("outbound_http")


async def _log_request(request: httpx.Request) -> None:
    request.extensions["outbound_started"] = monotonic()
    log.info("-> %s %s", request.method, request.url.host)


async def _log_response(response: httpx.Response) -> None:
    request = response.request
    log.info(
        "<- %s %s status=%d elapsed_ms=%.0f",
        request.method, request.url.host, response.status_code,
        (monotonic() - request.extensions["outbound_started"]) * 1000,
    )


def build_server(providers: Iterable[ToolProvider]) -> FastMCP:
    server = FastMCP(
        "agent-integrations",
        host="0.0.0.0",
        port=8080,
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            allowed_hosts=["mcp-server:8080", "127.0.0.1:8080", "localhost:8080"],
        ),
    )
    for provider in providers:
        provider.register_tools(server)
    return server


async def run() -> None:
    ics_url = os.getenv("ICS_URL", "").strip()
    ics_timezone = os.getenv("ICS_TIMEZONE", "").strip() or "UTC"
    async with httpx.AsyncClient(
        timeout=10, event_hooks={"request": [_log_request], "response": [_log_response]}
    ) as client:
        server = build_server([
            ICalProvider(client, ics_url, ZoneInfo(ics_timezone)),
            GitHubProvider(client),
        ])
        await server.run_streamable_http_async()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for logger_name in ("httpx", "httpcore"):
        logging.getLogger(logger_name).setLevel(logging.WARNING)
    asyncio.run(run())
