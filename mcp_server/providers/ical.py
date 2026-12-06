import asyncio
import logging
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

import httpx
import recurring_ical_events
from icalendar import Calendar, Event
from mcp.server.fastmcp import FastMCP
from typing_extensions import TypedDict

logger = logging.getLogger(__name__)

RESULT_LIMIT = 50
FEED_DOWNLOAD_TIMEOUT = 10.0
MAX_RANGE = timedelta(days=90)


class AllDayCalendarEvent(TypedDict):
    title: str
    start: str
    end: str
    location: str | None
    kind: Literal["all_day"]


class TimedCalendarEvent(TypedDict):
    title: str
    start: str
    end: str
    location: str | None
    kind: Literal["timed"]


CalendarEvent = AllDayCalendarEvent | TimedCalendarEvent


class CalendarResponse(TypedDict):
    timezone: str
    events: list[CalendarEvent]
    truncated: bool


def _parse_boundary(value: str) -> datetime:
    if value.endswith("Z"):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            pass
    raise ValueError("Use an ISO timestamp ending in Z")


def _serialize_event(event: Event, start_utc: datetime, end_utc: datetime) -> CalendarEvent:
    title = str(event.get("SUMMARY", ""))
    raw_location = event.get("LOCATION")
    location = str(raw_location) if raw_location is not None else None
    event_start = event.start
    if not isinstance(event_start, datetime):
        return {
            "kind": "all_day",
            "title": title,
            "start": event_start.isoformat(),
            "end": event.end.isoformat(),
            "location": location,
        }
    return {
        "kind": "timed",
        "title": title,
        "start": start_utc.isoformat().removesuffix("+00:00") + "Z",
        "end": end_utc.isoformat().removesuffix("+00:00") + "Z",
        "location": location,
    }


class ICalProvider:
    def __init__(self, client: httpx.AsyncClient, url: str, timezone: ZoneInfo):
        self._client = client
        self._url = url
        self._timezone = timezone

    def register_tools(self, server: FastMCP) -> None:
        if not self._url:
            logger.info("list_external_events disabled because ICS_URL is empty")
            return

        server.tool()(self.list_external_events)

    async def list_external_events(self, start: str, end: str) -> CalendarResponse:
        """List events from the external calendar in an inclusive-start, exclusive-end range.

        Pass UTC timestamps ending in Z, such as 2026-12-06T09:00:00Z.
        For a local calendar day, convert its midnight boundaries to UTC first.
        The range can span up to 90 days. Events with kind "timed" use UTC timestamps
        ending in Z. Events with kind "all_day" use dates with an exclusive end date.
        """
        range_start = _parse_boundary(start)
        range_end = _parse_boundary(end)
        if not timedelta(0) < range_end - range_start <= MAX_RANGE:
            raise ValueError("Calendar range must be positive and at most 90 days")

        try:
            async with asyncio.timeout(FEED_DOWNLOAD_TIMEOUT):
                response = await self._client.get(self._url, follow_redirects=True)
            response.raise_for_status()
            calendar = Calendar.from_ical(response.content)
            occurrences = recurring_ical_events.of(calendar).between(
                range_start.astimezone(self._timezone), range_end.astimezone(self._timezone)
            )
            events: list[tuple[datetime, CalendarEvent]] = []
            for event in occurrences:
                if event.get("STATUS") == "CANCELLED":
                    continue
                start_utc = self._to_utc(event.start)
                end_utc = self._to_utc(event.end)
                # The recurrence library can include events on a range boundary.
                if start_utc >= range_end or (start_utc < range_start and end_utc <= range_start):
                    continue
                events.append((start_utc, _serialize_event(event, start_utc, end_utc)))
            events.sort(key=lambda e: e[0])
            logger.info("list_external_events completed events=%d", len(events))
            return {
                "timezone": self._timezone.key,
                "events": [event for _, event in events[:RESULT_LIMIT]],
                "truncated": len(events) > RESULT_LIMIT,
            }
        except httpx.HTTPStatusError as exc:
            logger.warning("Calendar feed returned HTTP %s", exc.response.status_code)
        except (httpx.RequestError, TimeoutError) as exc:
            logger.warning("Calendar request failed (%s)", type(exc).__name__)
        except (KeyError, TypeError, ValueError, OverflowError):
            logger.warning("Calendar feed returned invalid iCalendar data")
        raise RuntimeError("External calendar is unavailable")

    def _to_utc(self, value: date | datetime) -> datetime:
        if not isinstance(value, datetime):
            value = datetime.combine(value, time.min)
        if value.utcoffset() is None:
            value = value.replace(tzinfo=self._timezone)
        return value.astimezone(UTC)
