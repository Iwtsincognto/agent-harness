import asyncio
import json
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from mcp_server import build_server
from providers.scheduler import (
    Reminder,
    ReminderLimitError,
    SchedulerProvider,
    SchedulerWorker,
    build_reminder_payload,
    compute_next_cron_fire,
)
from providers.scheduler.publisher import new_traceparent

URL = "http://mcp-server:8080/mcp"


class InMemoryReminderStore:
    def __init__(self) -> None:
        self.items: dict[str, Reminder] = {}

    async def create_reminder(
        self,
        *,
        user_id: int,
        text: str,
        next_fire_at: datetime,
        cron_expr: str | None,
        timezone: str,
        max_active: int,
    ) -> Reminder:
        active = sum(
            1 for item in self.items.values() if item.user_id == user_id and item.status == "pending"
        )
        if active >= max_active:
            raise ReminderLimitError(f"active reminder limit ({max_active}) reached")

        reminder = Reminder(
            reminder_id=str(uuid.uuid4()),
            user_id=user_id,
            text=text,
            cron_expr=cron_expr,
            timezone=timezone,
            next_fire_at=next_fire_at.astimezone(UTC),
            status="pending",
            fire_count=0,
            last_fired_at=None,
            created_at=datetime.now(UTC),
        )
        self.items[reminder.reminder_id] = reminder
        return reminder

    async def list_reminders(
        self,
        user_id: int,
        *,
        include_completed: bool = False,
        limit: int = 50,
    ) -> list[Reminder]:
        rows = [
            item
            for item in self.items.values()
            if item.user_id == user_id and (include_completed or item.status == "pending")
        ]
        rows.sort(key=lambda item: (item.next_fire_at, item.reminder_id))
        return rows[:limit]

    async def cancel_reminder(self, user_id: int, reminder_id: str) -> bool:
        item = self.items.get(reminder_id)
        if item is None or item.user_id != user_id or item.status != "pending":
            return False
        self.items[reminder_id] = replace(item, status="cancelled")
        return True

    async def process_due_reminder(
        self,
        now: datetime,
        on_due: Callable[[Reminder], Awaitable[datetime | None]],
    ) -> bool:
        now_utc = now.astimezone(UTC)
        due = [
            item
            for item in self.items.values()
            if item.status == "pending" and item.next_fire_at <= now_utc
        ]
        if not due:
            return False
        due.sort(key=lambda item: (item.next_fire_at, item.reminder_id))
        reminder = due[0]
        next_fire_at = await on_due(reminder)
        if next_fire_at is None:
            self.items[reminder.reminder_id] = replace(
                reminder,
                status="sent",
                fire_count=reminder.fire_count + 1,
                last_fired_at=now_utc,
            )
        else:
            self.items[reminder.reminder_id] = replace(
                reminder,
                next_fire_at=next_fire_at.astimezone(UTC),
                fire_count=reminder.fire_count + 1,
                last_fired_at=now_utc,
            )
        return True


class FakePublisher:
    def __init__(self, *, fail_once: bool = False) -> None:
        self.published: list[tuple[str, dict]] = []
        self._fail_once = fail_once

    async def publish_reminder(self, reminder: Reminder, *, fired_at: datetime) -> str:
        if self._fail_once:
            self._fail_once = False
            raise RuntimeError("broker temporarily down")
        reply_id, raw = build_reminder_payload(reminder, fired_at=fired_at)
        self.published.append((reply_id, json.loads(raw)))
        return reply_id


async def _call(
    session: ClientSession,
    name: str,
    arguments: dict,
    *,
    meta: dict | None = None,
):
    return await session.call_tool(name, arguments, meta=meta)


def test_scheduler_registration_hides_user_id_and_skips_when_unconfigured():
    async def run() -> None:
        disabled = build_server([SchedulerProvider(None)])
        assert await disabled.list_tools() == []

        enabled = build_server([SchedulerProvider(InMemoryReminderStore())])
        tools = {tool.name: tool for tool in await enabled.list_tools()}
        assert set(tools) == {
            "get_current_time",
            "create_reminder",
            "list_reminders",
            "cancel_reminder",
        }
        for tool in tools.values():
            props = tool.inputSchema.get("properties", {})
            assert "ctx" not in props
            assert "user_id" not in props

    asyncio.run(run())


def test_scheduler_crud_isolation_and_privacy_over_streamable_http(caplog):
    caplog.set_level("INFO", logger="scheduler.provider")
    now = datetime(2026, 12, 6, 17, 0, 0, tzinfo=UTC)
    store = InMemoryReminderStore()
    provider = SchedulerProvider(
        store, ZoneInfo("Europe/Moscow"), max_active_per_user=3, now_fn=lambda: now
    )
    server = build_server([provider])

    async def run() -> None:
        app = server.streamable_http_app()
        async with (
            server.session_manager.run(),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app)) as hc,
            streamable_http_client(URL, http_client=hc) as (read, write, _),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            await session.list_tools()

            time_res = await _call(session, "get_current_time", {})
            assert not time_res.isError
            assert time_res.structuredContent == {
                "utc": "2026-12-06T17:00:00Z",
                "timezone": "Europe/Moscow",
                "local": "2026-12-06T20:00:00+03:00",
            }

            missing_uid = await _call(
                session, "create_reminder", {"text": "secret note", "delay_seconds": 60}
            )
            assert missing_uid.isError

            created1 = await _call(
                session,
                "create_reminder",
                {"text": "секретный текст напоминания", "delay_seconds": 120},
                meta={"user_id": 101},
            )
            assert not created1.isError
            rem1 = created1.structuredContent
            assert rem1 is not None
            assert rem1["next_fire_at"] == "2026-12-06T17:02:00Z"
            assert rem1["cron"] is None
            assert rem1["status"] == "pending"

            created2 = await _call(
                session,
                "create_reminder",
                {"text": "Call mom", "fire_at": "2026-12-06T18:30:00Z"},
                meta={"user_id": 101},
            )
            assert not created2.isError
            assert created2.structuredContent["next_fire_at"] == "2026-12-06T18:30:00Z"

            created3 = await _call(
                session,
                "create_reminder",
                {"text": "Daily standup", "cron": "0 9 * * *", "timezone": "Europe/Moscow"},
                meta={"user_id": 101},
            )
            assert not created3.isError
            assert created3.structuredContent["cron"] == "0 9 * * *"
            assert created3.structuredContent["next_fire_at"] == "2026-12-07T06:00:00Z"

            over_limit = await _call(
                session,
                "create_reminder",
                {"text": "4th reminder", "delay_seconds": 60},
                meta={"user_id": 101},
            )
            assert over_limit.isError

            other_list = await _call(session, "list_reminders", {}, meta={"user_id": 202})
            assert not other_list.isError
            assert other_list.structuredContent == {"reminders": [], "count": 0}

            other_cancel = await _call(
                session,
                "cancel_reminder",
                {"reminder_id": rem1["reminder_id"]},
                meta={"user_id": 202},
            )
            assert not other_cancel.isError
            assert other_cancel.structuredContent == {
                "reminder_id": rem1["reminder_id"],
                "cancelled": False,
            }

            own_cancel = await _call(
                session,
                "cancel_reminder",
                {"reminder_id": rem1["reminder_id"]},
                meta={"user_id": 101},
            )
            assert not own_cancel.isError
            assert own_cancel.structuredContent == {
                "reminder_id": rem1["reminder_id"],
                "cancelled": True,
            }

            active_list = await _call(session, "list_reminders", {}, meta={"user_id": 101})
            assert active_list.structuredContent["count"] == 2

            all_list = await _call(
                session, "list_reminders", {"include_completed": True}, meta={"user_id": 101}
            )
            assert all_list.structuredContent["count"] == 3

    asyncio.run(run())
    assert "секретный текст напоминания" not in caplog.text
    assert "Call mom" not in caplog.text


def test_scheduler_validation_rejects_bad_inputs():
    now = datetime(2026, 12, 6, 17, 0, 0, tzinfo=UTC)
    store = InMemoryReminderStore()
    server = build_server([SchedulerProvider(store, now_fn=lambda: now)])

    async def run() -> None:
        app = server.streamable_http_app()
        async with (
            server.session_manager.run(),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app)) as hc,
            streamable_http_client(URL, http_client=hc) as (read, write, _),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            await session.list_tools()

            bad_cases = [
                {"text": "   ", "delay_seconds": 60},
                {"text": "ok\x00bad", "delay_seconds": 60},
                {"text": "no schedule"},
                {"text": "both", "delay_seconds": 60, "fire_at": "2026-12-06T18:00:00Z"},
                {"text": "zero delay", "delay_seconds": 0},
                {"text": "past fire_at", "fire_at": "2026-12-06T16:59:59Z"},
                {"text": "no Z suffix", "fire_at": "2026-12-06T18:00:00+00:00"},
                {"text": "6-field cron", "cron": "*/10 * * * * *"},
                {"text": "bad cron", "cron": "99 99 * * *"},
                {"text": "bad tz", "cron": "0 9 * * *", "timezone": "Mars/Olympus"},
            ]
            for args in bad_cases:
                res = await _call(session, "create_reminder", args, meta={"user_id": 1})
                assert res.isError, f"expected error for {args}"

            bad_uuid = await _call(
                session, "cancel_reminder", {"reminder_id": "not-a-uuid"}, meta={"user_id": 1}
            )
            assert bad_uuid.isError

            bool_uid = await _call(
                session,
                "create_reminder",
                {"text": "hi", "delay_seconds": 10},
                meta={"user_id": True},
            )
            assert bool_uid.isError

    asyncio.run(run())
    assert store.items == {}


def test_scheduler_worker_dispatches_one_shot_recurring_and_recovers_on_error(caplog):
    caplog.set_level("INFO", logger="scheduler.worker")
    clock = [datetime(2026, 3, 28, 7, 59, 0, tzinfo=UTC)]
    store = InMemoryReminderStore()

    async def run() -> None:
        one_shot = await store.create_reminder(
            user_id=555,
            text="Take medicine",
            next_fire_at=datetime(2026, 3, 28, 8, 0, 0, tzinfo=UTC),
            cron_expr=None,
            timezone="UTC",
            max_active=100,
        )
        recurring = await store.create_reminder(
            user_id=777,
            text="Morning alarm",
            next_fire_at=datetime(2026, 3, 28, 8, 0, 0, tzinfo=UTC),
            cron_expr="0 9 * * *",
            timezone="Europe/Berlin",
            max_active=100,
        )

        publisher = FakePublisher(fail_once=True)
        worker = SchedulerWorker(store, publisher, poll_interval=0.1, now_fn=lambda: clock[0])

        assert await worker.tick() == 0
        assert publisher.published == []

        clock[0] = datetime(2026, 3, 28, 8, 0, 0, tzinfo=UTC)
        with pytest.raises(RuntimeError, match="broker temporarily down"):
            await worker.tick()
        assert store.items[one_shot.reminder_id].status == "pending"
        assert store.items[recurring.reminder_id].fire_count == 0

        assert await worker.tick() == 2
        assert len(publisher.published) == 2

        by_user = {payload["user_id"]: (rid, payload) for rid, payload in publisher.published}
        _, p1 = by_user[555]
        assert p1 == {
            "v": 1,
            "reply_id": by_user[555][0],
            "task_id": None,
            "user_id": 555,
            "origin": "scheduler",
            "type": "reminder",
            "text": "Take medicine",
            "created_at": "2026-03-28T08:00:00Z",
        }
        assert store.items[one_shot.reminder_id].status == "sent"
        assert store.items[one_shot.reminder_id].fire_count == 1

        # 2026-03-29 Europe/Berlin переходит на CEST (UTC+2): 09:00 = 07:00 UTC.
        updated_rec = store.items[recurring.reminder_id]
        assert updated_rec.status == "pending"
        assert updated_rec.fire_count == 1
        assert updated_rec.next_fire_at == datetime(2026, 3, 29, 7, 0, 0, tzinfo=UTC)

        clock[0] = datetime(2026, 3, 29, 7, 0, 0, tzinfo=UTC)
        assert await worker.tick() == 1
        assert len(publisher.published) == 3
        first_rec_reply_id = by_user[777][0]
        second_rec_reply_id = publisher.published[-1][0]
        assert second_rec_reply_id != first_rec_reply_id
        assert store.items[recurring.reminder_id].fire_count == 2
        assert store.items[recurring.reminder_id].next_fire_at == datetime(
            2026, 3, 30, 7, 0, 0, tzinfo=UTC
        )

    asyncio.run(run())
    assert "Take medicine" not in caplog.text
    assert "Morning alarm" not in caplog.text


def test_traceparent_and_cron_helper():
    tp = new_traceparent()
    parts = tp.split("-")
    assert len(parts) == 4
    assert parts[0] == "00"
    assert len(parts[1]) == 32
    assert len(parts[2]) == 16
    assert parts[3] == "01"

    base = datetime(2026, 12, 6, 17, 15, 0, tzinfo=UTC)
    assert compute_next_cron_fire("*/15 * * * *", "UTC", after=base) == base + timedelta(minutes=15)
