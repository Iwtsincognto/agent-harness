import asyncio
import json
from unittest.mock import Mock

import pytest

from core.embedding import Embedding
from core.llm import Gateway, GatewayError
from core.memory import MemoryStore, register_memory_tools
from core.tools import ToolRegistry

USER_ID = 123


@pytest.fixture
def memory_tools():
    gateway = Mock(spec_set=Gateway)
    gateway.embed.return_value = Embedding((0.5,) * 1024)
    store = Mock(spec_set=MemoryStore)
    registry = ToolRegistry()
    register_memory_tools(registry, store, gateway, USER_ID)
    return registry, gateway, store


@pytest.mark.parametrize(("tool", "field"), [("save_memory", "text"), ("search_memory", "query")])
@pytest.mark.parametrize("value", [" \t\n ", "факт\x00"])
def test_memory_rejects_invalid_input_before_embedding(memory_tools, tool, field, value):
    registry, gateway, store = memory_tools

    result = asyncio.run(registry.execute(tool, json.dumps({field: value})))

    assert result.startswith("error:")
    gateway.embed.assert_not_awaited()
    store.save_memory.assert_not_awaited()
    store.search_memory.assert_not_awaited()


def test_save_memory_accepts_fact_at_limit_and_preserves_emoji(memory_tools):
    registry, gateway, store = memory_tools
    fact = "я" * 999 + "🔥"

    asyncio.run(registry.execute("save_memory", json.dumps({"text": f" {fact} "})))

    gateway.embed.assert_awaited_once_with(fact, input_type="search_document")
    store.save_memory.assert_awaited_once_with(USER_ID, fact, gateway.embed.return_value)


def test_search_memory_accepts_query_at_limit_and_returns_empty_list(memory_tools):
    registry, gateway, store = memory_tools
    query = "я" * 299 + "?"
    store.search_memory.return_value = []

    result = asyncio.run(registry.execute("search_memory", json.dumps({"query": query})))

    assert json.loads(result) == []
    gateway.embed.assert_awaited_once_with(query, input_type="search_query")
    store.search_memory.assert_awaited_once_with(USER_ID, gateway.embed.return_value, 5)


def test_save_memory_does_not_write_if_embedding_request_fails(memory_tools):
    registry, gateway, store = memory_tools
    gateway.embed.side_effect = GatewayError("embedding endpoint unavailable")

    with pytest.raises(GatewayError, match="embedding endpoint unavailable"):
        asyncio.run(registry.execute("save_memory", json.dumps({"text": "факт"})))

    store.save_memory.assert_not_awaited()
