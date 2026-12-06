import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from psycopg import AsyncConnection, Error
from psycopg_pool import AsyncConnectionPool


class ReminderLimitError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class Reminder:
    reminder_id: str
    user_id: int
    text: str
    cron_expr: str | None
    timezone: str
    next_fire_at: datetime
    status: str
    fire_count: int
    last_fired_at: datetime | None
    created_at: datetime


class ReminderStore(Protocol):
    async def create_reminder(
        self,
        *,
        user_id: int,
        text: str,
        next_fire_at: datetime,
        cron_expr: str | None,
        timezone: str,
        max_active: int,
    ) -> Reminder: ...

    async def list_reminders(
        self,
        user_id: int,
        *,
        include_completed: bool = False,
        limit: int = 50,
    ) -> list[Reminder]: ...

    async def cancel_reminder(self, user_id: int, reminder_id: str) -> bool: ...

    async def process_due_reminder(
        self,
        now: datetime,
        on_due: Callable[[Reminder], Awaitable[datetime | None]],
    ) -> bool: ...


def _row_to_reminder(row: tuple) -> Reminder:
    (
        reminder_id,
        user_id,
        text,
        cron_expr,
        timezone,
        next_fire_at,
        status,
        fire_count,
        last_fired_at,
        created_at,
    ) = row
    return Reminder(
        reminder_id=str(reminder_id),
        user_id=int(user_id),
        text=str(text),
        cron_expr=cron_expr,
        timezone=str(timezone),
        next_fire_at=next_fire_at.astimezone(UTC),
        status=str(status),
        fire_count=int(fire_count),
        last_fired_at=last_fired_at.astimezone(UTC) if last_fired_at is not None else None,
        created_at=created_at.astimezone(UTC),
    )


class PostgresReminderStore:
    def __init__(self, database_url: str):
        self._pool = AsyncConnectionPool(
            database_url,
            min_size=1,
            max_size=4,
            timeout=5,
            kwargs={"connect_timeout": 5},
            configure=self._configure_connection,
            open=False,
        )

    @staticmethod
    async def _configure_connection(conn: AsyncConnection) -> None:
        async with conn.transaction():
            await conn.execute("SET statement_timeout = '5s'")
            await conn.execute("SET lock_timeout = '2s'")

    async def open(self) -> None:
        await self._pool.open(wait=True, timeout=5)

    async def close(self) -> None:
        await self._pool.close()

    @asynccontextmanager
    async def _connect(self) -> AsyncIterator[AsyncConnection]:
        try:
            async with self._pool.connection() as conn:
                yield conn
        except Error as error:
            raise RuntimeError(f"scheduler database error ({type(error).__name__})") from None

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
        reminder_id = str(uuid.uuid4())
        async with self._connect() as conn, conn.transaction():
            # Сериализуем проверку лимита активных напоминаний на пользователя.
            await conn.execute("SELECT pg_advisory_xact_lock(%s)", (user_id,))
            count_cur = await conn.execute(
                "SELECT count(*) FROM reminders WHERE user_id = %s AND status = 'pending'",
                (user_id,),
            )
            count_row = await count_cur.fetchone()
            if count_row is not None and int(count_row[0]) >= max_active:
                raise ReminderLimitError(f"active reminder limit ({max_active}) reached")

            cursor = await conn.execute(
                """
                INSERT INTO reminders (
                    reminder_id, user_id, text, cron_expr, timezone, next_fire_at
                )
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING reminder_id, user_id, text, cron_expr, timezone, next_fire_at,
                          status, fire_count, last_fired_at, created_at
                """,
                (
                    reminder_id,
                    user_id,
                    text,
                    cron_expr,
                    timezone,
                    next_fire_at.astimezone(UTC),
                ),
            )
            row = await cursor.fetchone()
            if row is None:
                raise RuntimeError("failed to insert reminder")
            return _row_to_reminder(row)

    async def list_reminders(
        self,
        user_id: int,
        *,
        include_completed: bool = False,
        limit: int = 50,
    ) -> list[Reminder]:
        async with self._connect() as conn:
            if include_completed:
                cursor = await conn.execute(
                    """
                    SELECT reminder_id, user_id, text, cron_expr, timezone, next_fire_at,
                           status, fire_count, last_fired_at, created_at
                    FROM reminders
                    WHERE user_id = %s
                    ORDER BY next_fire_at, reminder_id
                    LIMIT %s
                    """,
                    (user_id, limit),
                )
            else:
                cursor = await conn.execute(
                    """
                    SELECT reminder_id, user_id, text, cron_expr, timezone, next_fire_at,
                           status, fire_count, last_fired_at, created_at
                    FROM reminders
                    WHERE user_id = %s AND status = 'pending'
                    ORDER BY next_fire_at, reminder_id
                    LIMIT %s
                    """,
                    (user_id, limit),
                )
            return [_row_to_reminder(row) for row in await cursor.fetchall()]

    async def cancel_reminder(self, user_id: int, reminder_id: str) -> bool:
        async with self._connect() as conn, conn.transaction():
            cursor = await conn.execute(
                """
                UPDATE reminders
                SET status = 'cancelled', updated_at = now()
                WHERE reminder_id = %s AND user_id = %s AND status = 'pending'
                """,
                (reminder_id, user_id),
            )
            return cursor.rowcount == 1

    async def process_due_reminder(
        self,
        now: datetime,
        on_due: Callable[[Reminder], Awaitable[datetime | None]],
    ) -> bool:
        now_utc = now.astimezone(UTC)
        async with self._connect() as conn, conn.transaction():
            cursor = await conn.execute(
                """
                SELECT reminder_id, user_id, text, cron_expr, timezone, next_fire_at,
                       status, fire_count, last_fired_at, created_at
                FROM reminders
                WHERE status = 'pending' AND next_fire_at <= %s
                ORDER BY next_fire_at, reminder_id
                LIMIT 1
                FOR UPDATE SKIP LOCKED
                """,
                (now_utc,),
            )
            row = await cursor.fetchone()
            if row is None:
                return False

            reminder = _row_to_reminder(row)
            next_fire_at = await on_due(reminder)
            if next_fire_at is None:
                await conn.execute(
                    """
                    UPDATE reminders
                    SET status = 'sent',
                        fire_count = fire_count + 1,
                        last_fired_at = %s,
                        updated_at = %s
                    WHERE reminder_id = %s
                    """,
                    (now_utc, now_utc, reminder.reminder_id),
                )
            else:
                await conn.execute(
                    """
                    UPDATE reminders
                    SET next_fire_at = %s,
                        fire_count = fire_count + 1,
                        last_fired_at = %s,
                        updated_at = %s
                    WHERE reminder_id = %s
                    """,
                    (next_fire_at.astimezone(UTC), now_utc, now_utc, reminder.reminder_id),
                )
            return True
