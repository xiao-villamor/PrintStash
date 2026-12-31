"""Endpoint proposals and retrieval settings reject ambiguous inference inputs."""

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.schemas.inference import EndpointProposal, SearchSettings


class TestEndpointProposal:
    def test_normalizes_endpoint_url(self):
        proposal = EndpointProposal(
            base_url="HTTPS://EXAMPLE.test:8443/v1///",
            model="test",
            native_dimension=768,
        )

        assert proposal.base_url == "https://example.test:8443/v1"
        assert proposal.host == "example.test"

    def test_masks_credentials(self):
        proposal = EndpointProposal.model_validate(
            {
                "base_url": "http://test/v1",
                "model": "test",
                "kind": "chat",
                "api_key": "test-key",
                "headers": {"X-Test": "test-header"},
            }
        )

        encoded = proposal.model_dump(mode="json")

        assert encoded["api_key"] == "**********"
        assert encoded["headers"] == {"X-Test": "**********"}
        assert "test-key" not in repr(proposal)
        assert "test-header" not in repr(proposal)

    @pytest.mark.parametrize(
        ("values", "error"),
        [
            ({"base_url": "https://test/%2e%2e/v1"}, "inference_endpoint_invalid"),
            ({"headers": {"X-Key": "one", "x-key": "two"}}, "inference_header_invalid"),
            ({"api_key": "bad\rkey"}, "inference_header_invalid"),
            (
                {"api_key": "key", "headers": {"authorization": "token"}},
                "inference_authorization_ambiguous",
            ),
        ],
        ids=["traversal", "duplicate", "control", "authorization"],
    )
    def test_rejects_invalid_parameters(self, values, error):
        with pytest.raises(ValidationError, match=error):
            EndpointProposal.model_validate(
                {
                    "base_url": "http://test/v1",
                    "model": "test",
                    "kind": "chat",
                    **values,
                }
            )

    @pytest.mark.parametrize("field", ["configuration_version", "identity"])
    def test_rejects_server_fields(self, field):
        with pytest.raises(ValidationError) as exc:
            EndpointProposal.model_validate(
                {
                    "base_url": "http://test/v1",
                    "model": "test",
                    "kind": "chat",
                    field: "1" * 32,
                }
            )

        assert exc.value.errors()[0]["loc"] == (field,)
        assert exc.value.errors()[0]["type"] == "extra_forbidden"

    @pytest.mark.parametrize(
        ("values", "error"),
        [
            ({}, "embedding_text_dimension_required"),
            (
                {"native_dimension": 768, "supports_images": True},
                "embedding_text_dimension_required",
            ),
            (
                {"native_dimension": 768, "prefer_responses": True},
                "embedding_text_dimension_required",
            ),
            ({"kind": "chat", "native_dimension": 768}, "chat_dimension_forbidden"),
        ],
        ids=["missing-dimension", "images", "responses", "chat-dimension"],
    )
    def test_rejects_incompatible_kind(self, values, error):
        with pytest.raises(ValidationError, match=error):
            EndpointProposal.model_validate(
                {"base_url": "http://test/v1", "model": "test", **values}
            )


class TestSearchSettings:
    @pytest.mark.parametrize(
        "values",
        [
            {"lexical_weight": 0},
            {"semantic_weight": 11},
            {"rrf_k": 0},
            {"query_timeout_seconds": 31},
            {"semantic_floor": 2},
            {"semantic_floor": float("nan")},
            {"semantic_floors": {"model-alias": 0.5}},
            {"semantic_floors": {"a" * 64: -2}},
        ],
    )
    def test_validates_advanced_retrieval_settings(self, values):
        with pytest.raises(ValidationError):
            SearchSettings(**values)

    def test_reads_retrieval_defaults_from_environment(self, monkeypatch):
        from app.schemas import inference

        monkeypatch.setenv("VAULT_AI_SEARCH_QUERY_TIMEOUT_SECONDS", "2")
        monkeypatch.setenv("VAULT_AI_SEARCH_LEXICAL_WEIGHT", "2")
        monkeypatch.setenv("VAULT_AI_SEARCH_RRF_K", "50")
        monkeypatch.setattr(inference, "environment", Settings())

        result = SearchSettings()

        assert (result.query_timeout_seconds, result.lexical_weight, result.rrf_k) == (
            2,
            2,
            50,
        )
        assert not result.enabled
