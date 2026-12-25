"""Untrusted chat output cannot escape closed schemas or trigger additional dialect work."""

from copy import deepcopy
from unittest.mock import patch

import pytest
from printstash_core.inference import EmbeddingError
from printstash_core.inference.chat import ChatInput, ChatResult
from printstash_core.inference.context import InferenceContext

from app.modules.inference.chat import RemoteChatProvider
from app.modules.inference.endpoint import EndpointConfig

SCHEMA = {
    "type": "object",
    "properties": {"caption": {"type": "string"}},
    "required": ["caption"],
    "additionalProperties": False,
}
REQUEST = ChatInput("Describe", "boat", SCHEMA)


@pytest.fixture
def provider():
    return RemoteChatProvider(EndpointConfig(base_url="http://test/v1", model="test"))


class TestRemoteChatProvider:
    def test_repairs_nonconforming_json(self, provider):
        typed = RemoteChatProvider(provider.endpoint, dialect="json")
        request = ChatInput("Describe", "boat", deepcopy(SCHEMA), max_output_tokens=64)
        context = InferenceContext.bounded(10)
        attempts = []
        replies = iter(['{"unexpected":"private"}', '{"caption":"Boat"}'])

        def respond(_endpoint, _path, payload, *, context):
            attempts.append(deepcopy(payload))
            return {
                "choices": [
                    {"finish_reason": "stop", "message": {"content": next(replies)}}
                ]
            }

        with patch("app.modules.inference.chat.post_json", side_effect=respond) as post:
            result = typed.complete(request, context=context)

        assert result == ChatResult({"caption": "Boat"}, "json", "validated_json", True)
        assert request.schema == SCHEMA
        assert all(call.kwargs["context"] is context for call in post.call_args_list)
        first, retry = attempts
        assert first["max_tokens"] == 64
        assert [message["role"] for message in first["messages"]] == ["system", "user"]
        assert retry == {
            **first,
            "messages": [
                *first["messages"],
                {
                    "role": "user",
                    "content": "The previous output was invalid. Return one JSON object conforming exactly to the schema, with no additional properties or surrounding text.",
                },
            ],
        }

    @pytest.mark.parametrize(("dialect", "attempts"), [("json_schema", 1), ("json", 2)])
    def test_limits_invalid_output_attempts(self, provider, dialect, attempts):
        typed = RemoteChatProvider(provider.endpoint, dialect=dialect)
        body = {
            "choices": [
                {"finish_reason": "stop", "message": {"content": '{"caption":42}'}}
            ]
        }

        with patch("app.modules.inference.chat.post_json", return_value=body) as post:
            with pytest.raises(EmbeddingError, match="chat_output_invalid"):
                typed.complete(REQUEST)

        assert post.call_count == attempts

    def test_rejects_numeric_overflow_in_structured_output(self, provider):
        schema = {
            "type": "object",
            "properties": {"score": {"type": "number"}},
            "required": ["score"],
            "additionalProperties": False,
        }
        body = {
            "choices": [
                {"finish_reason": "stop", "message": {"content": '{"score":1e999}'}}
            ]
        }

        with patch("app.modules.inference.chat.post_json", return_value=body):
            with pytest.raises(EmbeddingError, match="chat_output_invalid"):
                provider.complete(ChatInput("Score", "boat", schema))

    @pytest.mark.parametrize(
        "body",
        [
            {"choices": []},
            {"choices": ["invalid"]},
            {"choices": [{"finish_reason": "length", "message": {"content": "{}"}}]},
            {"choices": [{"finish_reason": "stop", "message": {"refusal": "no"}}]},
            {"choices": [{"finish_reason": "stop", "message": {"content": None}}]},
            {
                "choices": [
                    {"finish_reason": "stop", "message": {"content": "x" * 16385}}
                ]
            },
            {
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": '{"caption":"one","caption":"two"}'},
                    }
                ]
            },
            {
                "choices": [
                    {"finish_reason": "stop", "message": {"content": '{"caption":NaN}'}}
                ]
            },
        ],
        ids=[
            "empty",
            "shape",
            "unfinished",
            "refused",
            "null",
            "over-cap",
            "duplicate-property",
            "nonfinite",
        ],
    )
    def test_rejects_malformed_chat_envelopes(self, provider, body):
        with patch("app.modules.inference.chat.post_json", return_value=body):
            with pytest.raises(EmbeddingError, match="chat_output_invalid"):
                provider.complete(REQUEST)

    @pytest.mark.parametrize(
        "schema",
        [
            {
                "type": "object",
                "additionalProperties": False,
                "description": "x" * 33000,
            },
            {"type": "object"},
            {"type": "array"},
            {"type": "object", "additionalProperties": False, "required": "invalid"},
            {
                "type": "object",
                "additionalProperties": False,
                "properties": {"x": {"type": "string", "pattern": "(a+)+"}},
            },
            {**SCHEMA, "allOf": [{"$ref": "https://test.invalid/schema"}]},
        ],
        ids=["bytes", "open-properties", "root-type", "invalid-schema", "regex", "ref"],
    )
    def test_rejects_unbounded_schemas(self, provider, schema):
        with patch("app.modules.inference.chat.post_json") as post:
            with pytest.raises(EmbeddingError, match="chat_schema_invalid"):
                provider.complete(ChatInput("Describe", "boat", schema))

        post.assert_not_called()

    @pytest.mark.parametrize(
        "calls",
        [[], [{"type": "function", "function": {"name": "other", "arguments": "{}"}}]],
        ids=["empty", "wrong-function"],
    )
    def test_rejects_unrequested_tools(self, provider, calls):
        typed = RemoteChatProvider(provider.endpoint, dialect="tools")
        with patch(
            "app.modules.inference.chat.post_json",
            return_value={
                "choices": [
                    {"finish_reason": "tool_calls", "message": {"tool_calls": calls}}
                ]
            },
        ):
            with pytest.raises(EmbeddingError, match="chat_output_invalid"):
                typed.complete(REQUEST)

    def test_requires_image_capability(self, provider):
        with pytest.raises(EmbeddingError, match="chat_images_unavailable"):
            provider.complete(
                ChatInput("Describe", "boat", SCHEMA, (b"\xff\xd8\xffdata",))
            )

    def test_rejects_unknown_dialects(self, provider):
        with pytest.raises(EmbeddingError, match="chat_dialect_invalid"):
            RemoteChatProvider(provider.endpoint, dialect="unknown")

    @pytest.mark.parametrize(
        "body",
        [
            {"status": "incomplete"},
            {"status": "completed", "output": []},
            {
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "refusal"}],
                    }
                ],
            },
        ],
        ids=["unfinished", "missing-message", "refused"],
    )
    def test_rejects_malformed_responses_envelopes(self, provider, body):
        typed = RemoteChatProvider(provider.endpoint, dialect="responses")
        with patch("app.modules.inference.chat.post_json", return_value=body):
            with pytest.raises(EmbeddingError, match="chat_output_invalid"):
                typed.complete(REQUEST)
