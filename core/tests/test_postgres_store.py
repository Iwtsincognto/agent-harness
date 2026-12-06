import asyncio
from unittest.mock import Mock

import pytest
from psycopg_pool import AsyncConnectionPool, PoolTimeout

from core import postgres_store


def test_store_open_waits_for_connection(monkeypatch):
    pool = Mock(spec_set=AsyncConnectionPool)
    pool.open.side_effect = PoolTimeout("database unavailable")
    monkeypatch.setattr(postgres_store, "AsyncConnectionPool", Mock(return_value=pool))

    async def run():
        store = postgres_store.PostgresConversationStore("postgresql://unused")
        with pytest.raises(PoolTimeout):
            await store.open()

    asyncio.run(run())
    pool.open.assert_awaited_once_with(wait=True, timeout=5)
