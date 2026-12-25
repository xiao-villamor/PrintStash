"""OAuth grants rotate once and remain tied to an active PrintStash account."""

import time
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from mcp.server.auth.provider import (
    AuthorizationParams,
    AuthorizeError,
    IdentityAssertionParams,
    RegistrationError,
    TokenError,
)
from mcp.shared.auth import OAuthClientInformationFull
from pydantic import AnyUrl

from app.core.url_safety import PinnedTarget
from app.modules.identity import mcp_oauth
from app.modules.identity.mcp_oauth import READ_SCOPE, PrintStashOAuth

RESOURCE = "https://vault.example.test/mcp"
CLIENT_METADATA = "https://client.example.test/client.json"


@pytest.fixture
def provider():
    return PrintStashOAuth(RESOURCE)


@pytest.fixture
def client_record():
    return OAuthClientInformationFull(
        client_id="test-client",
        client_name="OAuth fixture",
        redirect_uris=[AnyUrl("http://localhost:9000/callback")],
        token_endpoint_auth_method="none",
    )


@pytest.fixture
def authorization_params(client_record):
    return AuthorizationParams(
        state="test-state",
        scopes=[READ_SCOPE],
        code_challenge="A" * 43,
        redirect_uri=client_record.redirect_uris[0],
        redirect_uri_provided_explicitly=True,
        resource=RESOURCE,
    )


@pytest_asyncio.fixture
async def issued_code(provider, client_record, authorization_params, make_user):
    user = make_user()
    pending = await provider.authorize(client_record, authorization_params)
    nonce = pending.rsplit("/", 1)[1]
    review = provider.review(nonce, None)
    assert review is not None
    redirect = provider.decide(nonce, review[0], user, approved=True)
    assert redirect is not None
    token = parse_qs(urlsplit(redirect).query)["code"][0]
    code = await provider.load_authorization_code(client_record, token)
    assert code is not None
    return user, code


@pytest.fixture
def issued_grant(provider, client_record, db_session, make_user):
    user = make_user()
    tokens = provider._issue(
        db_session,
        user,
        client_record.client_id,
        [READ_SCOPE],
        uuid4().hex,
        int(time.time()) + 600,
    )
    return user, tokens


@pytest.mark.asyncio
class TestAuthorizationCode:
    async def test_a_consumed_code_cannot_issue_another_grant(
        self, provider, client_record, issued_code
    ):
        _, code = issued_code
        await provider.exchange_authorization_code(client_record, code)

        with pytest.raises(TokenError, match="expired or was used") as error:
            await provider.exchange_authorization_code(client_record, code)
        assert error.value.error == "invalid_grant"

    async def test_deactivated_account_cannot_exchange_a_code(
        self, provider, client_record, issued_code, db_session
    ):
        user, code = issued_code
        user.is_active = False
        db_session.add(user)
        db_session.commit()

        with pytest.raises(TokenError, match="session is no longer valid") as error:
            await provider.exchange_authorization_code(client_record, code)
        assert error.value.error == "invalid_grant"


@pytest.mark.asyncio
class TestRefreshGrant:
    async def test_rotation_invalidates_the_previous_access_token(
        self, provider, client_record, issued_grant
    ):
        _, original = issued_grant
        record = await provider.load_refresh_token(
            client_record, original.refresh_token
        )
        assert record is not None

        rotated = await provider.exchange_refresh_token(client_record, record, [])

        assert await provider.load_access_token(original.access_token) is None
        assert await provider.load_access_token(rotated.access_token) is not None
        assert rotated.scope == READ_SCOPE

    async def test_a_consumed_refresh_record_cannot_issue_another_grant(
        self, provider, client_record, issued_grant
    ):
        _, original = issued_grant
        record = await provider.load_refresh_token(
            client_record, original.refresh_token
        )
        assert record is not None
        await provider.exchange_refresh_token(client_record, record, [READ_SCOPE])

        with pytest.raises(TokenError, match="expired or was used") as error:
            await provider.exchange_refresh_token(client_record, record, [READ_SCOPE])
        assert error.value.error == "invalid_grant"

    async def test_deactivated_account_cannot_refresh_an_existing_grant(
        self, provider, client_record, issued_grant, db_session
    ):
        user, original = issued_grant
        record = await provider.load_refresh_token(
            client_record, original.refresh_token
        )
        assert record is not None
        user.is_active = False
        db_session.add(user)
        db_session.commit()

        with pytest.raises(TokenError, match="session is no longer valid") as error:
            await provider.exchange_refresh_token(client_record, record, [])
        assert error.value.error == "invalid_grant"


@pytest.mark.asyncio
class TestClientRegistration:
    async def test_declines_an_identity_assertion_grant(self, provider, client_record):
        params = IdentityAssertionParams(assertion="unsupported", resource=RESOURCE)
        with pytest.raises(TokenError) as error:
            await provider.exchange_identity_assertion(client_record, params)
        assert error.value.error == "unsupported_grant_type"

    @pytest.mark.parametrize(
        "uri",
        [
            "http://client.example.test/callback",
            "ftp://client.example.test/callback",
            "https://client.example.test/callback#fragment",
        ],
    )
    async def test_rejects_an_unsupported_redirect(self, provider, client_record, uri):
        client = client_record.model_copy(update={"redirect_uris": [AnyUrl(uri)]})

        with pytest.raises(RegistrationError, match="HTTPS or loopback"):
            await provider.register_client(client)

    async def test_allows_https_redirects(self, provider, client_record):
        client = client_record.model_copy(
            update={"redirect_uris": [AnyUrl("https://client.example.test/callback")]}
        )

        await provider.register_client(client_info=client)

        assert (
            await provider.get_client(client.client_id)
        ).redirect_uris == client.redirect_uris

    @pytest.mark.parametrize(
        "client_id", ["unregistered", "https://client.example.test/", "https://[broken"]
    )
    async def test_does_not_discover_an_invalid_client_document_url(
        self, provider, client_id
    ):
        assert await provider.get_client(client_id) is None

    @pytest.mark.parametrize(
        "reply",
        [
            pytest.param(httpx.Response(200, content=b"x" * 16_385), id="oversized"),
            pytest.param(httpx.Response(404), id="http-error"),
            pytest.param(
                httpx.Response(
                    200,
                    json={
                        "client_id": "https://other.example.test/client.json",
                        "client_name": "OAuth fixture",
                        "redirect_uris": ["https://client.example.test/callback"],
                        "token_endpoint_auth_method": "none",
                    },
                ),
                id="unrelated-client",
            ),
        ],
    )
    async def test_ignores_invalid_published_client_metadata(
        self, provider, monkeypatch, reply
    ):
        monkeypatch.setattr(
            mcp_oauth,
            "resolve_public_target",
            lambda url: PinnedTarget(url, "client.example.test", 443, "192.0.2.1"),
        )
        monkeypatch.setattr(
            mcp_oauth,
            "pinned_transport",
            lambda _target: httpx.MockTransport(lambda _request: reply),
        )

        assert await provider.get_client(CLIENT_METADATA) is None


@pytest.mark.asyncio
class TestAuthorize:
    @pytest.mark.parametrize(
        ("resource", "scopes", "message"),
        [
            pytest.param(
                "https://other.example.test/mcp",
                [READ_SCOPE],
                "Choose this PrintStash MCP URL",
                id="different-vault",
            ),
            pytest.param(
                RESOURCE,
                ["printstash:edit"],
                "Request the PrintStash read scope",
                id="without-read-scope",
            ),
        ],
    )
    async def test_rejects_unsupported_authorization(
        self, provider, client_record, authorization_params, resource, scopes, message
    ):
        params = authorization_params.model_copy(
            update={"resource": resource, "scopes": scopes}
        )

        with pytest.raises(AuthorizeError, match=message):
            await provider.authorize(client_record, params)
