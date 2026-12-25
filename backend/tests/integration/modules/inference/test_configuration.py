"""Stored endpoint versions select providers without mutating serving configuration."""

import pytest
from printstash_core.inference import EmbeddingError, EmbeddingSpace

from app.core.errors import ErrorKind, OperationError
from app.modules.inference import configuration
from app.schemas.inference import EndpointProposal


class TestEndpointConfiguration:
    def test_lists_endpoints_in_id_order(self, db_session, make_inference_endpoint):
        second = make_inference_endpoint(id=9)
        first = make_inference_endpoint(id=3, kind="chat")

        rows = configuration.list_endpoints(db_session)

        assert [row.id for row in rows] == [first.id, second.id]

    def test_rejects_an_endpoint_without_an_id(self, make_inference_endpoint):
        endpoint = make_inference_endpoint().model_copy(update={"id": None})

        with pytest.raises(ValueError, match="^inference_endpoint_id_missing$"):
            configuration.read(endpoint)

    def test_rejects_a_missing_probe_dimension(self, db_session):
        proposal = EndpointProposal(
            base_url="http://inference.test/v1", model="test", native_dimension=4
        ).model_copy(update={"native_dimension": None})

        with pytest.raises(OperationError) as error:
            configuration.create(db_session, proposal)

        assert error.value.kind is ErrorKind.INVALID
        assert error.value.detail == "embedding_space_invalid"
        assert configuration.list_endpoints(db_session) == []


class TestEmbeddingProvider:
    def test_disables_local_queries_when_local_opt_in_is_off(self, db_session):
        space = EmbeddingSpace(
            model_key="test-local",
            model_revision="v1",
            dimension=4,
            modality="text",
            render_recipe="v1",
            provider="onnx_cpu",
        )
        with pytest.raises(EmbeddingError, match="embedding_local_disabled"):
            configuration.embedding_provider(db_session, space)

    def test_loads_the_exact_endpoint_version(
        self, db_session, make_inference_endpoint
    ):
        endpoint = make_inference_endpoint()
        config = configuration.load(endpoint)
        space = EmbeddingSpace(
            model_key=config.model,
            model_revision=config.revision,
            dimension=endpoint.native_dimension,
            modality="text",
            render_recipe="v1",
            provider="openai_compatible",
            provider_config_hash=config.identity,
        )

        provider = configuration.embedding_provider(db_session, space)

        assert provider.space == space
        assert provider.endpoint.identity == config.identity

    def test_rejects_a_missing_endpoint_version(
        self, db_session, make_inference_endpoint
    ):
        endpoint = make_inference_endpoint()
        config = configuration.load(endpoint)
        space = EmbeddingSpace(
            model_key=config.model,
            model_revision=config.revision,
            dimension=4,
            modality="text",
            render_recipe="v1",
            provider="openai_compatible",
            provider_config_hash="f" * 64,
        )

        with pytest.raises(EmbeddingError, match="inference_endpoint_unavailable"):
            configuration.embedding_provider(db_session, space)


class TestChatProvider:
    def test_loads_probed_chat_capabilities(self, db_session, make_inference_endpoint):
        endpoint = make_inference_endpoint(kind="chat", supports_images=True)

        provider = configuration.chat_provider(db_session, endpoint.id)

        assert provider.supports_images is True
        assert provider.endpoint.identity == endpoint.config_hash

    def test_rejects_embedding_endpoints_as_chat(
        self, db_session, make_inference_endpoint
    ):
        endpoint = make_inference_endpoint()

        with pytest.raises(EmbeddingError, match="inference_chat_unavailable"):
            configuration.chat_provider(db_session, endpoint.id)


class TestLoad:
    @pytest.mark.parametrize(
        "revision",
        ["b33106f585b9ce46904ad7443a3b52b7a63e231c", "main"],
        ids=["pinned", "moving"],
    )
    def test_discloses_only_pinned_model_capabilities(
        self, db_session, make_inference_endpoint, revision
    ):
        from app.modules.inference.endpoint import EndpointConfig

        endpoint = make_inference_endpoint(
            native_dimension=1024,
            config=EndpointConfig(
                base_url="http://inference.test/v1",
                model="admin-alias",
                model_repo="mixedbread-ai/mxbai-embed-large-v1",
                revision=revision,
            ),
        )

        result = configuration.read(endpoint)

        assert result.model_repo == "mixedbread-ai/mxbai-embed-large-v1"
        assert result.mrl_dimensions == (
            [64, 128, 256, 512] if revision != "main" else []
        )

    def test_rejects_corrupt_configuration_identities(
        self, db_session, make_inference_endpoint
    ):
        endpoint = make_inference_endpoint(config_hash="a" * 64)

        with pytest.raises(EmbeddingError, match="inference_configuration_mismatch"):
            configuration.load(endpoint)
