import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from psycopg import AsyncConnection, Error
from psycopg_pool import AsyncConnectionPool

from .embedding import Embedding
from .history import ChatMessage, ChatSummary, Context
from .models import Reply, Task


class PostgresConversationStore:
    def __init__(self, database_url: str):
        self._pool = AsyncConnectionPool(
            database_url,
            min_size=1,
            max_size=1,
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
            raise RuntimeError(f"conversation database error ({type(error).__name__})") from None

    async def list_messages(self, user_id: int) -> list[ChatMessage]:
        async with self._connect() as conn:
            return await self._list_messages(conn, user_id)

    async def load_context(self, user_id: int) -> Context:
        async with self._connect() as conn:
            cursor = await conn.execute(
                "SELECT summary, through_message_no FROM chat_summaries WHERE user_id = %s",
                (user_id,),
            )
            row = await cursor.fetchone()
            summary = ChatSummary(*row) if row is not None else None
            after_message_no = summary.through_message_no if summary is not None else 0
            messages = await self._list_messages(conn, user_id, after_message_no)
            return Context(messages=tuple(messages), summary=summary)

    @staticmethod
    async def _list_messages(
        conn: AsyncConnection, user_id: int, after_message_no: int = 0
    ) -> list[ChatMessage]:
        cursor = await conn.execute(
            """
            SELECT role, text, message_no, task_id
            FROM messages
            WHERE user_id = %s AND message_no > %s
            ORDER BY message_no
            """,
            (user_id, after_message_no),
        )
        return [
            ChatMessage(role, text, message_no, str(task_id))
            for role, text, message_no, task_id in await cursor.fetchall()
        ]

    async def find_answer(self, task: Task) -> Reply | None:
        async with self._connect() as conn:
            return await self._find_answer(conn, task)

    async def save_turn(self, task: Task, reply: Reply) -> Reply:
        async with self._connect() as conn:
            # Serialize inserts per user so a summary cursor cannot skip a late commit.
            await self._lock_user(conn, task.user_id)
            await conn.execute(
                """
                INSERT INTO messages (user_id, task_id, role, text, source, created_at)
                VALUES (%s, %s, 'user', %s, %s, %s),
                       (%s, %s, 'assistant', %s, %s, %s)
                ON CONFLICT (task_id, role) DO NOTHING
                """,
                (
                    task.user_id,
                    task.task_id,
                    task.text,
                    task.source,
                    task.created_at,
                    task.user_id,
                    task.task_id,
                    reply.text,
                    task.source,
                    reply.created_at,
                ),
            )
            saved = await self._find_answer(conn, task)
            if saved is None:
                raise RuntimeError("chat history task ID belongs to another user or source")
            return saved

    async def save_summary(
        self, user_id: int, summary: ChatSummary, previous_message_no: int | None
    ) -> bool:
        async with self._connect() as conn:
            if previous_message_no is None:
                cursor = await conn.execute(
                    """
                    INSERT INTO chat_summaries (user_id, summary, through_message_no)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (user_id) DO NOTHING
                    """,
                    (user_id, summary.text, summary.through_message_no),
                )
            else:
                cursor = await conn.execute(
                    """
                    UPDATE chat_summaries
                    SET summary = %s, through_message_no = %s, updated_at = now()
                    WHERE user_id = %s AND through_message_no = %s AND through_message_no < %s
                    """,
                    (
                        summary.text,
                        summary.through_message_no,
                        user_id,
                        previous_message_no,
                        summary.through_message_no,
                    ),
                )
            return cursor.rowcount == 1

    async def save_memory(self, user_id: int, text: str, embedding: Embedding) -> None:
        async with self._connect() as conn:
            # Serialize the duplicate check with inserts from other worker processes.
            await self._lock_user(conn, user_id)
            await conn.execute(
                """
                INSERT INTO memories (user_id, text, embedding)
                SELECT %s, %s, %s::vector
                WHERE NOT EXISTS (SELECT FROM memories WHERE user_id = %s AND text = %s)
                """,
                (user_id, text, json.dumps(embedding.values), user_id, text),
            )

    async def search_memory(
        self, user_id: int, embedding: Embedding, limit: int
    ) -> list[str]:
        async with self._connect() as conn:
            cursor = await conn.execute(
                """
                SELECT text FROM memories
                WHERE user_id = %s
                ORDER BY embedding <=> %s::vector, memory_id
                LIMIT %s
                """,
                (user_id, json.dumps(embedding.values), limit),
            )
            return [text for (text,) in await cursor.fetchall()]

    @staticmethod
    async def _lock_user(conn: AsyncConnection, user_id: int) -> None:
        await conn.execute(
            "INSERT INTO users (user_id) VALUES (%s) ON CONFLICT (user_id) DO NOTHING", (user_id,)
        )
        await conn.execute("SELECT user_id FROM users WHERE user_id = %s FOR UPDATE", (user_id,))

    @staticmethod
    async def _find_answer(conn: AsyncConnection, task: Task) -> Reply | None:
        cursor = await conn.execute(
            """
            SELECT text, created_at
            FROM messages
            WHERE task_id = %s AND user_id = %s AND source = %s AND role = 'assistant'
            """,
            (task.task_id, task.user_id, task.source),
        )
        row = await cursor.fetchone()
        if row is None:
            return None
        text, created_at = row
        return Reply.answer(task, text, created_at=created_at)
