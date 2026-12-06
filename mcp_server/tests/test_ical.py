import asyncio
from zoneinfo import ZoneInfo

import httpx
import pytest

from mcp_server import build_server
from providers import ical
from providers.ical import ICalProvider

ICS_URL = "https://example.org/calendar.ics"

CALENDAR = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Test Calendar//EN
BEGIN:VEVENT
UID:lesson
DTSTAMP:20260301T000000Z
DTSTART;TZID=Europe/Berlin:20260328T090000
DTEND;TZID=Europe/Berlin:20260328T100000
RRULE:FREQ=DAILY;COUNT=4
EXDATE;TZID=Europe/Berlin:20260330T090000
SUMMARY:Lesson
LOCATION:Room 2
END:VEVENT
BEGIN:VEVENT
UID:all-day
DTSTAMP:20260301T000000Z
DTSTART;VALUE=DATE:20260329
SUMMARY:Holiday
END:VEVENT
BEGIN:VEVENT
UID:floating
DTSTAMP:20260301T000000Z
DTSTART:20260329T120000
SUMMARY:Office hours
END:VEVENT
BEGIN:VEVENT
UID:cancelled
DTSTAMP:20260301T000000Z
DTSTART:20260329T110000Z
DTEND:20260329T120000Z
SUMMARY:Cancelled
STATUS:CANCELLED
END:VEVENT
BEGIN:VEVENT
UID:at-end
DTSTAMP:20260301T000000Z
DTSTART:20260329T220000Z
DTEND:20260329T230000Z
SUMMARY:Starts the next day
END:VEVENT
END:VCALENDAR
"""


def test_calendar_expands_recurrence_and_normalizes_time_across_dst():
    def handle(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert str(request.url) == ICS_URL
        return httpx.Response(200, text=CALENDAR)

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            provider = ICalProvider(client, ICS_URL, ZoneInfo("Europe/Berlin"))
            response = await provider.list_external_events(
                "2026-03-28T23:00:00Z", "2026-03-29T22:00:00Z"
            )
            assert response == {
                "timezone": "Europe/Berlin",
                "truncated": False,
                "events": [
                    {
                        "title": "Holiday",
                        "start": "2026-03-29",
                        "end": "2026-03-30",
                        "kind": "all_day",
                        "location": None,
                    },
                    {
                        "title": "Lesson",
                        "start": "2026-03-29T07:00:00Z",
                        "end": "2026-03-29T08:00:00Z",
                        "kind": "timed",
                        "location": "Room 2",
                    },
                    {
                        "title": "Office hours",
                        "start": "2026-03-29T10:00:00Z",
                        "end": "2026-03-29T10:00:00Z",
                        "kind": "timed",
                        "location": None,
                    },
                ],
            }
            following_day = await provider.list_external_events(
                "2026-03-29T22:00:00Z", "2026-03-30T22:00:00Z"
            )
            assert [event["title"] for event in following_day["events"]] == ["Starts the next day"]

    asyncio.run(run())


def test_calendar_registration_depends_on_url_and_invalid_ranges_skip_fetch():
    def handle(request: httpx.Request) -> httpx.Response:
        pytest.fail(f"Unexpected calendar request to {request.url.host}")

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            timezone = ZoneInfo("UTC")
            assert await build_server([ICalProvider(client, "", timezone)]).list_tools() == []
            provider = ICalProvider(client, ICS_URL, timezone)
            (tool,) = await build_server([provider]).list_tools()
            assert tool.name == "list_external_events"
            assert tool.inputSchema["required"] == ["start", "end"]
            for invalid_start in (
                "2026-03-29",
                "2026-03-29T09:00:00",
                "2026-03-29T09:00:00+00:00",
                "2026-03-29T09:00:00+02:00",
            ):
                with pytest.raises(ValueError, match="timestamp ending in Z"):
                    await provider.list_external_events(invalid_start, "2026-03-30T00:00:00Z")
            with pytest.raises(ValueError, match="must be positive"):
                await provider.list_external_events("2026-03-30T00:00:00Z", "2026-03-29T00:00:00Z")

    asyncio.run(run())


def test_calendar_cancels_stalled_download(monkeypatch):
    monkeypatch.setattr(ical, "FEED_DOWNLOAD_TIMEOUT", 0.0)

    async def stalled(request):
        await asyncio.Event().wait()

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(stalled)) as client:
            provider = ICalProvider(client, ICS_URL, ZoneInfo("UTC"))
            with pytest.raises(RuntimeError, match="External calendar is unavailable"):
                await asyncio.wait_for(
                    provider.list_external_events("2026-03-28T00:00:00Z", "2026-03-29T00:00:00Z"),
                    timeout=1.0,
                )

    asyncio.run(run())
