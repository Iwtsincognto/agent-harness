import asyncio
import json
from unittest.mock import Mock

import pytest

from core.compaction import compact
from core.history import ChatMessage, ChatSummary, Context
from core.llm import Gateway, GatewayError, LLMResponse, ToolCall


def completed_turns(count: int, *, after_message_no: int = 0) -> tuple[ChatMessage, ...]:
    return tuple(
        ChatMessage(role, text, after_message_no + 2 * turn + offset, str(turn + 1))
        for turn in range(count)
        for role, text, offset in (
            ("user", f"Вопрос {turn + 1}", 1),
            ("assistant", f"Ответ {turn + 1}", 2),
        )
    )


@pytest.fixture
def gateway():
    gateway = Mock(spec_set=Gateway)
    gateway.count_input_tokens.return_value = 10
    gateway.chat.return_value = LLMResponse(content="  Новое резюме  ")
    return gateway


@pytest.mark.parametrize(("turns", "summarized_turns"), [(3, 1), (11, 8)])
def test_compact_keeps_two_recent_turns_and_caps_batch(gateway, turns, summarized_turns):
    previous = ChatSummary("Предыдущее резюме", 10)
    messages = completed_turns(turns, after_message_no=previous.through_message_no)
    context = Context(messages, previous)

    result = asyncio.run(compact(gateway, context, input_token_budget=10))

    assert result == ChatSummary("Новое резюме", 10 + 2 * summarized_turns)
    request = gateway.chat.await_args.args[0]
    gateway.count_input_tokens.assert_awaited_once_with(request)
    assert [message["role"] for message in request] == ["system", "user"]
    assert json.loads(request[1]["content"]) == {
        "previous_summary": previous.text,
        "messages": [
            {"role": message.role, "text": message.text}
            for message in messages[: 2 * summarized_turns]
        ],
    }


def test_compact_reduces_over_budget_batch_without_splitting_interleaved_turns(gateway):
    messages = (
        ChatMessage("user", "Вопрос 1", 1, "1"),
        ChatMessage("user", "Вопрос 2", 2, "2"),
        ChatMessage("assistant", "Ответ 1", 3, "1"),
        ChatMessage("assistant", "Ответ 2", 4, "2"),
        *completed_turns(5)[4:],
    )
    gateway.count_input_tokens.side_effect = [11, 10]

    result = asyncio.run(compact(gateway, Context(messages), input_token_budget=10))

    assert result == ChatSummary("Новое резюме", 4)
    attempts = [call.args[0] for call in gateway.count_input_tokens.await_args_list]
    assert [len(json.loads(request[1]["content"])["messages"]) for request in attempts] == [6, 4]
    gateway.chat.assert_awaited_once_with(attempts[-1])


def test_compact_skips_context_with_fewer_than_three_complete_turns(gateway):
    messages = (*completed_turns(2), ChatMessage("user", "Вопрос 3", 5, "3"))

    assert asyncio.run(compact(gateway, Context(messages), input_token_budget=10)) is None

    gateway.count_input_tokens.assert_not_awaited()
    gateway.chat.assert_not_awaited()


def test_compact_skips_when_no_batch_fits(gateway):
    gateway.count_input_tokens.return_value = 11

    result = asyncio.run(compact(gateway, Context(completed_turns(3)), input_token_budget=10))

    assert result is None
    gateway.count_input_tokens.assert_awaited_once()
    gateway.chat.assert_not_awaited()


@pytest.mark.parametrize(
    "response",
    [
        LLMResponse(content="  "),
        LLMResponse(content="Обрезанное резюме", finish_reason="length"),
        LLMResponse(content="Резюме", tool_calls=(ToolCall("call-1", "search_memory", "{}"),)),
    ],
    ids=["empty", "truncated", "tool-call"],
)
def test_compact_rejects_incomplete_summary(gateway, response):
    gateway.chat.return_value = response

    with pytest.raises(GatewayError, match="incomplete context summary"):
        asyncio.run(compact(gateway, Context(completed_turns(3)), input_token_budget=10))
