import pytest

from core.llm import GatewayError, LLMResponse, ToolCall, Usage, _parse_response


def test_parse_text_response_and_usage():
    data = {
        "choices": [
            {
                "message": {"role": "assistant", "content": "привет"},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }
    res = _parse_response(data)
    assert res == LLMResponse(
        content="привет",
        tool_calls=(),
        finish_reason="stop",
        usage=Usage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
    )
    assert res.to_message() == {"role": "assistant", "content": "привет"}


def test_parse_tool_calls_response():
    data = {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {
                                "name": "read_file",
                                "arguments": '{"path": "README.md"}',
                            },
                        }
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ]
    }
    res = _parse_response(data)
    assert res.content == ""
    assert res.tool_calls == (
        ToolCall(id="call_1", name="read_file", arguments='{"path": "README.md"}'),
    )
    assert res.to_message() == {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": "call_1",
                "type": "function",
                "function": {"name": "read_file", "arguments": '{"path": "README.md"}'},
            }
        ],
    }


def test_parse_malformed_response_raises():
    with pytest.raises(GatewayError):
        _parse_response({"choices": []})
