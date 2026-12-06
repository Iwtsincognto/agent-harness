import asyncio
import json

import httpx
import pytest
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.transport_security import TransportSecuritySettings

from core import main
from core.mcp import McpHttpClient, McpTool, mcp_user_context, register_mcp_tools
from core.tools import ToolError, ToolRegistry

URL = "http://mcp-server:8080/mcp"


def _server() -> FastMCP:
    return FastMCP(
        "test",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(allowed_hosts=["mcp-server:8080"]),
    )


def test_register_and_call_tools_over_streamable_http(caplog):
    caplog.set_level("INFO", logger="outbound_http")
    server = _server()

    @server.tool()
    def web_search(query: str) -> dict:
        """Search the web."""
        return {"results": [{"title": query, "url": "https://example.org"}]}

    @server.tool(structured_output=False)
    def echo(message: str) -> str:
        return message

    async def run() -> None:
        app = server.streamable_http_app()
        client = McpHttpClient(
            URL + "?private-mcp-query", bearer_token="private-mcp-key",
            transport=httpx.ASGITransport(app=app),
        )
        registry = ToolRegistry()
        try:
            async with server.session_manager.run():
                await register_mcp_tools(registry, client)
                search, _ = [schema["function"] for schema in registry.schemas()]
                assert search["name"] == "mcp_web_search"
                assert search["description"] == "Search the web."
                assert search["parameters"]["required"] == ["query"]
                result = await registry.execute("mcp_web_search", '{"query":"события"}')
                assert json.loads(result) == {
                    "results": [{"title": "события", "url": "https://example.org"}]
                }
                assert await registry.execute("mcp_echo", '{"message":"private-tool-argument"}') == (
                    "private-tool-argument"
                )
        finally:
            await client.aclose()

    asyncio.run(run())
    assert "operation=initialize status=200" in caplog.text
    assert "operation=tools/list status=200" in caplog.text
    assert "operation=tools/call status=200" in caplog.text
    assert "private-mcp-query" not in caplog.text
    assert "private-mcp-key" not in caplog.text
    assert "private-tool-argument" not in caplog.text


def test_unavailable_mcp_server_does_not_register_tools():
    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    async def run() -> None:
        client = McpHttpClient(URL, transport=httpx.MockTransport(handle))
        registry = ToolRegistry()
        try:
            with pytest.raises(ToolError, match="MCP request failed"):
                await register_mcp_tools(registry, client)
            assert registry.schemas() == []
        finally:
            await client.aclose()

    asyncio.run(run())


@pytest.mark.parametrize("local_available", [True, False])
def test_tavily_and_local_mcp_clients(monkeypatch, local_available):
    local = _server()
    tavily = FastMCP(
        "tavily",
        streamable_http_path="/mcp/",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(allowed_hosts=["mcp.tavily.com"]),
    )

    @local.tool(structured_output=False)
    def list_external_events() -> str:
        return "calendar events"

    @tavily.tool(structured_output=False)
    def tavily_search(query: str) -> str:
        return f"search results: {query}"

    @tavily.tool(structured_output=False)
    def tavily_crawl() -> str:
        return "crawl results"

    local_app = httpx.ASGITransport(app=local.streamable_http_app())
    tavily_app = httpx.ASGITransport(app=tavily.streamable_http_app())
    tavily_url = "https://mcp.tavily.com/mcp/"
    tavily_methods = []

    def client_for(url, *, bearer_token="", forward_user_id=False):
        if url == URL:
            assert forward_user_id is True
        else:
            assert forward_user_id is False

        async def handle(request):
            if url == URL:
                assert request.url == httpx.URL(URL)
                assert "Authorization" not in request.headers
                if not local_available:
                    raise httpx.ConnectError("unavailable", request=request)
                return await local_app.handle_async_request(request)
            assert request.url == httpx.URL(tavily_url)
            assert request.headers["Authorization"] == "Bearer test-key"
            tavily_methods.append(json.loads(request.content)["method"])
            return await tavily_app.handle_async_request(request)

        return McpHttpClient(
            url,
            bearer_token=bearer_token,
            forward_user_id=forward_user_id,
            transport=httpx.MockTransport(handle),
        )

    monkeypatch.setenv("MCP_SERVER_URL", URL)
    monkeypatch.setenv("TAVILY_API_KEY", "test-key")
    monkeypatch.setattr(main, "McpHttpClient", client_for)

    async def run() -> None:
        clients = main._build_mcp_clients()
        registry = ToolRegistry()
        try:
            async with local.session_manager.run(), tavily.session_manager.run():
                await main._register_mcp_clients(registry, clients)
                assert "mcp_tavily_crawl" not in registry
                assert await registry.execute("mcp_tavily_search", '{"query":"python"}') == (
                    "search results: python"
                )
                assert ("mcp_list_external_events" in registry) == local_available
                if local_available:
                    result = await registry.execute("mcp_list_external_events", "{}")
                    assert result == "calendar events"
        finally:
            for client in clients.values():
                await client.aclose()

    asyncio.run(run())
    assert "tools/list" in tavily_methods
    assert "tools/call" in tavily_methods


@pytest.mark.parametrize(
    ("listed", "error"),
    [(True, None), (False, "MCP tool is no longer available"), (False, "MCP request failed")],
)
def test_mcp_checks_tool_pages_before_calling(listed, error):
    methods = []

    def handle(request: httpx.Request) -> httpx.Response:
        message = json.loads(request.content)
        method = message["method"]
        methods.append(method)
        if method == "initialize":
            result = {
                "protocolVersion": message["params"]["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "test", "version": "1"},
            }
        elif method == "notifications/initialized":
            return httpx.Response(202)
        elif method == "tools/list":
            if not message.get("params"):
                result = {"tools": [], "nextCursor": "next"}
            elif error == "MCP request failed":
                return httpx.Response(503)
            elif listed:
                result = {"tools": [{"name": "web_search", "inputSchema": {"type": "object"}}]}
            else:
                result = {"tools": []}
        else:
            assert method == "tools/call"
            result = {"content": [{"type": "text", "text": "found"}]}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": message["id"], "result": result})

    async def run() -> None:
        client = McpHttpClient(URL, transport=httpx.MockTransport(handle))
        try:
            if error is None:
                assert await client.call_tool("web_search", {}) == "found"
            else:
                with pytest.raises(ToolError, match=error):
                    await client.call_tool("web_search", {})
        finally:
            await client.aclose()

    asyncio.run(run())
    expected_methods = ["initialize", "notifications/initialized", "tools/list", "tools/list"]
    if listed:
        expected_methods.append("tools/call")
    assert methods == expected_methods


def test_mcp_aliases_resolve_collisions_and_call_original_tools(caplog):
    long_name = "calendar." + "x" * 80
    original_names = [
        "github.search_issues",
        "github_search_issues",
        "github.search_issues",
        long_name,
        "",
        "...",
        "_",
    ]

    class Client:
        async def list_tools(self) -> list[McpTool]:
            return [McpTool(name, "", {"type": "object"}) for name in original_names]

        async def call_tool(self, name: str, arguments: dict) -> str:
            return name

    async def run() -> None:
        registry = ToolRegistry()
        await register_mcp_tools(registry, Client())
        names = [schema["function"]["name"] for schema in registry.schemas()]
        assert len(names) == 4
        long_alias = names[-1]
        assert len(long_alias) == 64
        assert await registry.execute("mcp_github_search_issues", "{}") == "github_search_issues"
        assert await registry.execute("mcp_github_search_issues_2", "{}") == "github.search_issues"
        assert await registry.execute(long_alias, "{}") == long_name
        assert await registry.execute("mcp__", "{}") == "_"
        assert "skipping MCP tool '': cannot form a chat function name" in caplog.text
        assert "skipping MCP tool '...': cannot form a chat function name" in caplog.text

    asyncio.run(run())


@pytest.mark.parametrize("last_taken_suffix", [64, 65])
def test_mcp_alias_suffix_limit(last_taken_suffix, caplog):
    class Client:
        async def list_tools(self) -> list[McpTool]:
            names = ["search_results"]
            names.extend(f"search_results_{index}" for index in range(2, last_taken_suffix + 1))
            names.extend(["search.results", "web.search"])
            return [McpTool(name, "", {"type": "object"}) for name in names]

        async def call_tool(self, name: str, arguments: dict) -> str:
            return name

    async def run() -> None:
        registry = ToolRegistry()
        await register_mcp_tools(registry, Client())
        assert await registry.execute("mcp_web_search", "{}") == "web.search"
        assert "mcp_search_results_66" not in registry
        last_result = await registry.execute("mcp_search_results_65", "{}")
        warning = "skipping MCP tool 'search.results': all 64 alias suffixes are taken"
        if last_taken_suffix == 64:
            assert last_result == "search.results"
            assert warning not in caplog.text
        else:
            assert last_result == "search_results_65"
            assert warning in caplog.text

    asyncio.run(run())


def test_mcp_tool_error_becomes_registry_error():
    server = _server()

    @server.tool()
    def web_search(query: str) -> str:
        raise ValueError("provider error details")

    async def run() -> None:
        app = server.streamable_http_app()
        client = McpHttpClient(URL, transport=httpx.ASGITransport(app=app))
        registry = ToolRegistry()
        try:
            async with server.session_manager.run():
                await register_mcp_tools(registry, client)
                assert await registry.execute("mcp_web_search", '{"query":"docs"}') == (
                    "error: MCP tool reported an error"
                )
        finally:
            await client.aclose()

    asyncio.run(run())


def test_mcp_filters_allowed_names_before_aliasing():
    class Client:
        async def list_tools(self) -> list[McpTool]:
            return [
                McpTool("web.search", "", {"type": "object"}),
                McpTool("web_search", "", {"type": "object"}),
            ]

        async def call_tool(self, name: str, arguments: dict) -> str:
            return name

    async def run() -> None:
        registry = ToolRegistry()
        await register_mcp_tools(registry, Client(), allowed_names=frozenset({"web.search"}))

        assert [schema["function"]["name"] for schema in registry.schemas()] == ["mcp_web_search"]
        assert await registry.execute("mcp_web_search", "{}") == "web.search"

    asyncio.run(run())


@pytest.mark.parametrize("forward_user_id", [True, False])
def test_mcp_forwards_user_id_meta_only_when_enabled(forward_user_id):
    server = _server()

    @server.tool()
    def whoami(ctx: Context) -> dict:
        meta = ctx.request_context.meta
        user_id = getattr(meta, "user_id", None) if meta is not None else None
        return {"user_id": user_id}

    async def run() -> None:
        app = server.streamable_http_app()
        client = McpHttpClient(
            URL,
            forward_user_id=forward_user_id,
            transport=httpx.ASGITransport(app=app),
        )
        registry = ToolRegistry()
        try:
            async with server.session_manager.run():
                await register_mcp_tools(registry, client)
                (schema,) = registry.schemas()
                assert "user_id" not in schema["function"]["parameters"].get("properties", {})
                with mcp_user_context(4242):
                    result = await registry.execute("mcp_whoami", "{}")
                expected = 4242 if forward_user_id else None
                assert json.loads(result) == {"user_id": expected}
        finally:
            await client.aclose()

    asyncio.run(run())
