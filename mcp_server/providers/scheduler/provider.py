import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from croniter import croniter
from mcp.server.fastmcp import Context, FastMCP
from typing_extensions import TypedDict

from .publisher import format_utc
from .store import Reminder, ReminderLimitError, ReminderStore
from .worker import compute_next_cron_fire

logger = logging.getLogger("scheduler.provider")

MAX_TEXT_CHARS = 1000
MAX_CRON_CHARS = 100
MAX_DELAY_SECONDS = 365 * 24 * 3600
MAX_FUTURE_HORIZON = timedelta(days=365 * 5)
MAX_ACTIVE_REMINDERS_PER_USER = 100
LIST_LIMIT = 50
DEFAULT_TIMEZONE = ZoneInfo("UTC")


class CurrentTimeResponse(TypedDict):
    utc: str
    timezone: str
    local: str


class ReminderItem(TypedDict):
    reminder_id: str
    text: str
    next_fire_at: str
    cron: str | None
    timezone: str
    status: str
    fire_count: int


class ReminderListResponse(TypedDict):
    reminders: list[ReminderItem]
    count: int


class CancelReminderResponse(TypedDict):
    reminder_id: str
    cancelled: bool


def _extract_user_id(ctx: Context) -> int:
    meta = ctx.request_context.meta if ctx.request_context is not None else None
    raw_user_id = getattr(meta, "user_id", None) if meta is not None else None
    if isinstance(raw_user_id, bool) or not isinstance(raw_user_id, int) or raw_user_id <= 0:
        raise ValueError("Missing valid user_id in MCP request metadata")
    return raw_user_id


def _validate_text(value: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError("Reminder text must be a non-empty string without null characters")
    cleaned = value.strip()
    if len(cleaned) > MAX_TEXT_CHARS:
        raise ValueError(f"Reminder text exceeds {MAX_TEXT_CHARS} characters")
    return cleaned


def _validate_timezone(value: str, default: ZoneInfo) -> ZoneInfo:
    raw = value.strip()
    if not raw:
        return default
    try:
        return ZoneInfo(raw)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"Unknown IANA timezone: {raw}") from exc


def _parse_utc_timestamp(value: str) -> datetime:
    if isinstance(value, str) and value.endswith("Z"):
        try:
            return datetime.fromisoformat(value).astimezone(UTC)
        except ValueError:
            pass
    raise ValueError("Use an ISO 8601 UTC timestamp ending in Z")


def _validate_cron(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Cron expression must be non-empty")
    cleaned = " ".join(value.strip().split())
    if len(cleaned) > MAX_CRON_CHARS:
        raise ValueError(f"Cron expression exceeds {MAX_CRON_CHARS} characters")
    # Разрешаем только стандартный 5-польный cron (шаг не чаще раза в минуту).
    if len(cleaned.split(" ")) != 5 or not croniter.is_valid(cleaned):
        raise ValueError("Use a valid 5-field cron expression like '0 9 * * *'")
    return cleaned


def _serialize_reminder(reminder: Reminder) -> ReminderItem:
    return {
        "reminder_id": reminder.reminder_id,
        "text": reminder.text,
        "next_fire_at": format_utc(reminder.next_fire_at),
        "cron": reminder.cron_expr,
        "timezone": reminder.timezone,
        "status": reminder.status,
        "fire_count": reminder.fire_count,
    }


class SchedulerProvider:
    def __init__(
        self,
        store: ReminderStore | None,
        default_timezone: ZoneInfo = DEFAULT_TIMEZONE,
        *,
        max_active_per_user: int = MAX_ACTIVE_REMINDERS_PER_USER,
        now_fn: Callable[[], datetime] | None = None,
    ):
        self._store = store
        self._default_timezone = default_timezone
        self._max_active_per_user = max_active_per_user
        self._now = now_fn or (lambda: datetime.now(UTC))

    def register_tools(self, server: FastMCP) -> None:
        if self._store is None:
            logger.info("scheduler tools disabled because scheduler store is not configured")
            return
        server.tool()(self.get_current_time)
        server.tool()(self.create_reminder)
        server.tool()(self.list_reminders)
        server.tool()(self.cancel_reminder)

    async def get_current_time(self, timezone: str = "") -> CurrentTimeResponse:
        """Return the current UTC and local time.

        Call this before computing an absolute fire_at timestamp or calendar range
        from a relative or local time phrase. Pass an optional IANA timezone name
        such as Europe/Moscow.
        """
        tz = _validate_timezone(timezone, self._default_timezone)
        now_utc = self._now().astimezone(UTC)
        now_local = now_utc.astimezone(tz)
        return {
            "utc": format_utc(now_utc),
            "timezone": tz.key,
            "local": now_local.isoformat(timespec="seconds"),
        }

    async def create_reminder(
        self,
        text: str,
        ctx: Context,
        delay_seconds: int | None = None,
        fire_at: str | None = None,
        cron: str | None = None,
        timezone: str = "",
    ) -> ReminderItem:
        """Create a scheduled reminder for the current user.

        Specify exactly one schedule mode:
        - delay_seconds: fire once after N seconds from now (e.g. 60 for 1 minute).
        - fire_at: fire once at a UTC ISO timestamp ending in Z (e.g. 2026-12-06T18:00:00Z).
          Call get_current_time first if converting a local or relative date.
        - cron: recurring 5-field cron expression (e.g. "0 9 * * *" for daily at 09:00),
          evaluated in `timezone` (IANA name, defaults to server timezone).
        """
        assert self._store is not None
        user_id = _extract_user_id(ctx)
        cleaned_text = _validate_text(text)
        tz = _validate_timezone(timezone, self._default_timezone)

        modes_specified = sum(
            value is not None for value in (delay_seconds, fire_at, cron)
        )
        if modes_specified != 1:
            raise ValueError("Specify exactly one of delay_seconds, fire_at, or cron")

        now_utc = self._now().astimezone(UTC)
        cron_expr: str | None = None

        if delay_seconds is not None:
            if isinstance(delay_seconds, bool) or not isinstance(delay_seconds, int):
                raise ValueError("delay_seconds must be an integer")
            if not 1 <= delay_seconds <= MAX_DELAY_SECONDS:
                raise ValueError(f"delay_seconds must be between 1 and {MAX_DELAY_SECONDS}")
            next_fire_at = now_utc + timedelta(seconds=delay_seconds)
        elif fire_at is not None:
            next_fire_at = _parse_utc_timestamp(fire_at)
            if next_fire_at <= now_utc:
                raise ValueError(f"fire_at must be in the future (now is {format_utc(now_utc)})")
            if next_fire_at > now_utc + MAX_FUTURE_HORIZON:
                raise ValueError("fire_at is too far in the future")
        else:
            assert cron is not None
            cron_expr = _validate_cron(cron)
            next_fire_at = compute_next_cron_fire(cron_expr, tz.key, after=now_utc)

        try:
            reminder = await self._store.create_reminder(
                user_id=user_id,
                text=cleaned_text,
                next_fire_at=next_fire_at,
                cron_expr=cron_expr,
                timezone=tz.key,
                max_active=self._max_active_per_user,
            )
        except ReminderLimitError as exc:
            raise ValueError(str(exc)) from exc

        logger.info(
            "create_reminder completed reminder_id=%s user_id=%d recurring=%s",
            reminder.reminder_id,
            user_id,
            reminder.cron_expr is not None,
        )
        return _serialize_reminder(reminder)

    async def list_reminders(
        self,
        ctx: Context,
        include_completed: bool = False,
    ) -> ReminderListResponse:
        """List reminders belonging to the current user.

        By default returns only active (pending) reminders ordered by next_fire_at.
        Set include_completed=true to include sent and cancelled reminders.
        """
        assert self._store is not None
        user_id = _extract_user_id(ctx)
        reminders = await self._store.list_reminders(
            user_id, include_completed=bool(include_completed), limit=LIST_LIMIT
        )
        logger.info("list_reminders completed user_id=%d count=%d", user_id, len(reminders))
        items = [_serialize_reminder(reminder) for reminder in reminders]
        return {"reminders": items, "count": len(items)}

    async def cancel_reminder(
        self,
        reminder_id: str,
        ctx: Context,
    ) -> CancelReminderResponse:
        """Cancel an active reminder belonging to the current user by its reminder_id UUID."""
        assert self._store is not None
        user_id = _extract_user_id(ctx)
        try:
            parsed_id = str(uuid.UUID(reminder_id.strip()))
        except (AttributeError, ValueError) as exc:
            raise ValueError("reminder_id must be a valid UUID") from exc

        cancelled = await self._store.cancel_reminder(user_id, parsed_id)
        logger.info(
            "cancel_reminder completed reminder_id=%s user_id=%d cancelled=%s",
            parsed_id,
            user_id,
            cancelled,
        )
        return {"reminder_id": parsed_id, "cancelled": cancelled}
