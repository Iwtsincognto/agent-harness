import asyncio
import logging
import re
from typing import Literal

import httpx
from mcp.server.fastmcp import FastMCP
from typing_extensions import TypedDict

logger = logging.getLogger(__name__)

GITHUB_API_URL = "https://api.github.com"
GITHUB_REQUEST_TIMEOUT = 10.0
PAGE_SIZE = 20
BODY_LIMIT = 4_000
REPOSITORY_PART = re.compile(r"[A-Za-z0-9_.-]+")
GitHubState = Literal["open", "closed", "all"]


class GitHubItem(TypedDict):
    number: int
    title: str
    state: str
    url: str
    author: str | None
    created_at: str
    updated_at: str
    closed_at: str | None


class GitHubDescription(TypedDict):
    body: str
    body_truncated: bool


class GitHubIssueSummary(GitHubItem):
    state_reason: str | None
    labels: list[str]


class GitHubIssue(GitHubIssueSummary, GitHubDescription):
    pass


class GitHubPullRequestSummary(GitHubItem):
    draft: bool
    merged_at: str | None


class GitHubPullRequest(GitHubPullRequestSummary, GitHubDescription):
    head_branch: str
    base_branch: str


class GitHubIssues(TypedDict):
    issues: list[GitHubIssueSummary]
    next_page: int | None


class GitHubPullRequests(TypedDict):
    pull_requests: list[GitHubPullRequestSummary]
    next_page: int | None


def _repository_url(owner: str, repo: str) -> str:
    for part in (owner, repo):
        if part in {".", ".."} or not REPOSITORY_PART.fullmatch(part):
            raise ValueError("Pass the GitHub owner and repository name as separate arguments")
    return f"{GITHUB_API_URL}/repos/{owner}/{repo}"


def _item(data: dict) -> GitHubItem:
    user = data["user"]
    return {
        "number": data["number"],
        "title": data["title"],
        "state": data["state"],
        "url": data["html_url"],
        "author": user["login"] if user is not None else None,
        "created_at": data["created_at"],
        "updated_at": data["updated_at"],
        "closed_at": data["closed_at"],
    }


def _description(data: dict) -> GitHubDescription:
    body = data["body"] or ""
    return {"body": body[:BODY_LIMIT], "body_truncated": len(body) > BODY_LIMIT}


def _issue(data: dict) -> GitHubIssueSummary:
    return {
        **_item(data),
        "state_reason": data.get("state_reason"),
        "labels": [label if isinstance(label, str) else label["name"] for label in data["labels"]],
    }


def _pull_request(data: dict) -> GitHubPullRequestSummary:
    return {**_item(data), "draft": data["draft"], "merged_at": data["merged_at"]}


class GitHubProvider:
    def __init__(self, client: httpx.AsyncClient):
        self._client = client

    def register_tools(self, server: FastMCP) -> None:
        server.tool()(self.github_get_issue)
        server.tool()(self.github_list_issues)
        server.tool()(self.github_get_pull_request)
        server.tool()(self.github_list_pull_requests)

    async def github_get_issue(self, owner: str, repo: str, issue_number: int) -> GitHubIssue:
        """Read an issue and its description from a public GitHub repository."""
        if issue_number < 1:
            raise ValueError("Issue number must be positive")
        response = await self._get(f"{_repository_url(owner, repo)}/issues/{issue_number}")
        try:
            data = response.json()
            issue: GitHubIssue = {**_issue(data), **_description(data)}
        except (KeyError, TypeError, ValueError):
            raise RuntimeError("GitHub returned an invalid issue response") from None
        if "pull_request" in data:
            raise ValueError("This number belongs to a pull request. Use github_get_pull_request.")
        return issue

    async def github_list_issues(
        self, owner: str, repo: str, state: GitHubState = "open", page: int = 1,
    ) -> GitHubIssues:
        """List issues in a public GitHub repository, newest first.

        Each GitHub page has up to 20 entries before pull requests are filtered out.
        Follow next_page when it is not null, even if the current page has no issues.
        """
        data, next_page = await self._list_page(f"{_repository_url(owner, repo)}/issues", state, page)
        try:
            issues = [_issue(item) for item in data if "pull_request" not in item]
        except (KeyError, TypeError, ValueError):
            raise RuntimeError("GitHub returned an invalid issue list") from None
        return {"issues": issues, "next_page": next_page}

    async def github_get_pull_request(
        self, owner: str, repo: str, pull_number: int,
    ) -> GitHubPullRequest:
        """Read a public GitHub pull request by number, including its description and branches."""
        if pull_number < 1:
            raise ValueError("Pull request number must be positive")
        response = await self._get(f"{_repository_url(owner, repo)}/pulls/{pull_number}")
        try:
            data = response.json()
            return {
                **_pull_request(data),
                **_description(data),
                "head_branch": data["head"]["ref"],
                "base_branch": data["base"]["ref"],
            }
        except (KeyError, TypeError, ValueError):
            raise RuntimeError("GitHub returned an invalid pull request response") from None

    async def github_list_pull_requests(
        self, owner: str, repo: str, state: GitHubState = "open", page: int = 1,
    ) -> GitHubPullRequests:
        """List up to 20 pull requests in a public GitHub repository, newest first.

        Use next_page to fetch more results when it is not null.
        """
        data, next_page = await self._list_page(f"{_repository_url(owner, repo)}/pulls", state, page)
        try:
            pull_requests = [_pull_request(item) for item in data]
        except (KeyError, TypeError, ValueError):
            raise RuntimeError("GitHub returned an invalid pull request list") from None
        return {"pull_requests": pull_requests, "next_page": next_page}

    async def _list_page(self, url: str, state: GitHubState, page: int) -> tuple[list[dict], int | None]:
        if page < 1:
            raise ValueError("Page number must be positive")
        response = await self._get(
            url,
            params={
                "state": state, "page": page, "per_page": PAGE_SIZE,
                "sort": "created", "direction": "desc",
            },
        )
        try:
            data = response.json()
        except ValueError:
            raise RuntimeError("GitHub returned an invalid list response") from None
        if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
            raise RuntimeError("GitHub returned an invalid list response")
        return data, page + 1 if "next" in response.links else None

    async def _get(
        self, url: str, *, params: dict[str, str | int] | None = None,
    ) -> httpx.Response:
        try:
            async with asyncio.timeout(GITHUB_REQUEST_TIMEOUT):
                response = await self._client.get(
                    url, params=params, headers={"Accept": "application/vnd.github+json"},
                )
        except (httpx.RequestError, TimeoutError) as exc:
            logger.warning("GitHub request failed (%s)", type(exc).__name__)
            raise RuntimeError("GitHub is temporarily unavailable") from None

        if response.status_code == 404:
            raise RuntimeError("GitHub resource is missing or private")
        if response.status_code == 429 or (
            response.status_code == 403
            and (response.headers.get("X-RateLimit-Remaining") == "0"
                 or "Retry-After" in response.headers)
        ):
            raise RuntimeError("GitHub rate limit reached. Try again later.")
        if not response.is_success:
            raise RuntimeError(f"GitHub API returned HTTP {response.status_code}")
        return response
