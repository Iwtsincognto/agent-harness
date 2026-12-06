import asyncio

import httpx
import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from mcp_server import build_server
from providers.github import BODY_LIMIT, GitHubProvider


def test_github_tools_read_public_issues_and_pull_requests_through_mcp():
    issue = {
        "number": 12,
        "title": "Fix the example",
        "state": "open",
        "html_url": "https://github.com/octocat/Hello-World/issues/12",
        "body": "x" * (BODY_LIMIT + 1),
        "user": {"login": "octocat"},
        "created_at": "2026-03-01T10:00:00Z",
        "updated_at": "2026-03-02T10:00:00Z",
        "closed_at": None,
        "state_reason": None,
        "labels": [{"name": "bug"}],
    }
    pull_request = {
        "number": 8,
        "title": "Update the docs",
        "state": "closed",
        "html_url": "https://github.com/github/docs/pull/8",
        "body": "Update the getting started guide.",
        "user": None,
        "created_at": "2026-03-01T12:00:00Z",
        "updated_at": "2026-03-03T12:00:00Z",
        "closed_at": "2026-03-03T12:00:00Z",
        "merged_at": "2026-03-03T12:00:00Z",
        "draft": False,
        "head": {"ref": "docs-update"},
        "base": {"ref": "main"},
    }
    issue_summary = {
        "number": 12, "title": issue["title"], "state": "open", "url": issue["html_url"],
        "author": "octocat", "created_at": issue["created_at"], "updated_at": issue["updated_at"],
        "closed_at": None, "state_reason": None, "labels": ["bug"],
    }
    pull_request_summary = {
        "number": 8, "title": pull_request["title"], "state": "closed",
        "url": pull_request["html_url"], "author": None, "draft": False,
        "created_at": pull_request["created_at"], "updated_at": pull_request["updated_at"],
        "closed_at": pull_request["closed_at"], "merged_at": pull_request["merged_at"],
    }

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.host == "api.github.com"
        assert "Authorization" not in request.headers
        if request.url.path == "/repos/octocat/Hello-World/issues/12":
            return httpx.Response(200, json=issue)
        if request.url.path == "/repos/github/docs/pulls/8":
            return httpx.Response(200, json=pull_request)
        if request.url.path == "/repos/octocat/Hello-World/issues":
            assert request.url.params["state"] == "open"
            assert request.url.params["page"] == "1"
            return httpx.Response(200, json=[{"pull_request": {}}, issue])
        assert request.url.path == "/repos/github/docs/pulls"
        assert request.url.params["state"] == "closed"
        assert request.url.params["page"] == "2"
        assert request.url.params["per_page"] == "20"
        return httpx.Response(
            200,
            json=[pull_request],
            headers={"Link": '<https://api.github.com/repos/github/docs/pulls?page=3>; rel="next"'},
        )

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            server = build_server([GitHubProvider(client)])
            async with create_connected_server_and_client_session(server) as session:
                tools = await session.list_tools()
                assert {tool.name for tool in tools.tools} == {
                    "github_get_issue", "github_list_issues",
                    "github_get_pull_request", "github_list_pull_requests",
                }
                result = await session.call_tool("github_get_issue", {
                    "owner": "octocat", "repo": "Hello-World", "issue_number": 12,
                })
                assert not result.isError
                assert result.structuredContent == {
                    **issue_summary,
                    "body": "x" * BODY_LIMIT,
                    "body_truncated": True,
                }
                result = await session.call_tool("github_list_issues", {
                    "owner": "octocat", "repo": "Hello-World",
                })
                assert not result.isError
                assert result.structuredContent == {"issues": [issue_summary], "next_page": None}
                result = await session.call_tool("github_get_pull_request", {
                    "owner": "github", "repo": "docs", "pull_number": 8,
                })
                assert not result.isError
                assert result.structuredContent == {
                    **pull_request_summary,
                    "body": pull_request["body"],
                    "body_truncated": False,
                    "head_branch": "docs-update",
                    "base_branch": "main",
                }
                result = await session.call_tool("github_list_pull_requests", {
                    "owner": "github", "repo": "docs", "state": "closed", "page": 2,
                })
                assert not result.isError
                assert result.structuredContent == {
                    "pull_requests": [pull_request_summary],
                    "next_page": 3,
                }

    asyncio.run(run())


@pytest.mark.parametrize(("status", "headers", "error"), [
    (404, {}, "missing or private"),
    (403, {"X-RateLimit-Remaining": "0"}, "rate limit"),
    (429, {}, "rate limit"),
])
def test_github_reports_upstream_errors(status, headers, error):
    async def run() -> None:
        transport = httpx.MockTransport(lambda request: httpx.Response(status, headers=headers))
        async with httpx.AsyncClient(transport=transport) as client:
            with pytest.raises(RuntimeError, match=error):
                await GitHubProvider(client).github_get_issue("octocat", "Hello-World", 12)

    asyncio.run(run())


def test_github_rejects_repositories_with_path_segments():
    def handle(request: httpx.Request) -> httpx.Response:
        pytest.fail("Invalid repository should not make a request")

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            provider = GitHubProvider(client)
            for repo in ("../private", "..", "example%2Fprivate"):
                with pytest.raises(ValueError, match="repository name"):
                    await provider.github_list_pull_requests("octocat", repo)

    asyncio.run(run())
