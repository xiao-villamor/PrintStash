"""How a credential becomes authority, and where it stops short of it.

A valid token is not a licence to write. The scope carried in it is separate from
who the user is, so a `read` token belonging to an admin must be refused by a
write endpoint — and a subject claim that is missing or not a number is a token
that cannot identify anybody, which must fail rather than resolve to whichever
user id a loose cast produces.

Both are small checks in front of every mutating endpoint, which is exactly why
they get their own rows: a regression here is not visible in any single
endpoint's tests.

Library keys and MCP connections reach only the routes that declare a matching
operation. The declaration lives on the endpoint function, so these rows drive
real routes: a lost mark refuses a legitimate caller, and a mark read as the
wrong kind admits one that was never granted that route.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from time import time

import pytest
from fastapi import Depends, FastAPI, HTTPException, WebSocket
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.api.command_execution import bounded_command
from app.core.security import (
    ApiKeyOperation,
    DelegatedMCPIdentity,
    McpPrinterOperation,
    allow_mcp_administration,
    allow_mcp_printer_operation,
    allow_scoped_api_key,
    delegated_mcp_identity,
    get_current_user,
    oauth2_scheme,
    require_auth,
)
from app.db.models import ApiKeyAccess, User
from app.modules.identity.auth import create_api_key
from tests.factories import user_config
from tests.factories.protocols import HeadersFor, MakeUser

LIBRARY_READ = ("GET", "/api/v1/models/page")
LIBRARY_EDIT = ("PATCH", "/api/v1/models/999999")
LIBRARY_UPLOAD = ("POST", "/api/v1/ingest/model")
PRINTER_READ = ("GET", "/api/v1/printers")
PRINTER_CONTROL = ("POST", "/api/v1/printers/999999/pause")
ADMINISTRATION = ("GET", "/api/v1/models/stats/prints")
UNDECLARED = ("GET", "/api/v1/auth/me")


@contextmanager
def _delegated(
    user: User,
    *,
    operations: Iterable[ApiKeyOperation] = (),
    printer_operations: Iterable[McpPrinterOperation] = (),
    administration: bool = False,
) -> Iterator[None]:
    assert user.id is not None
    token = delegated_mcp_identity.set(
        DelegatedMCPIdentity(
            user_id=user.id,
            auth_version=user.auth_version,
            expires_at=int(time()) + 600,
            operations=frozenset(operations),
            administration=administration,
            printer_operations=frozenset(printer_operations),
        )
    )
    try:
        yield
    finally:
        delegated_mcp_identity.reset(token)


class TestBearerToken:
    @pytest.mark.parametrize(
        "authorization",
        [
            pytest.param(None, id="absent"),
            pytest.param("Bearer", id="scheme-without-credential"),
            pytest.param("Bearer not-a-token", id="unverifiable"),
            pytest.param("Basic {token}", id="other-scheme"),
            pytest.param("{token}", id="credential-without-scheme"),
        ],
    )
    def test_refuses_a_request_without_a_valid_bearer(
        self,
        client: TestClient,
        make_user: MakeUser,
        headers_for: HeadersFor,
        authorization: str | None,
    ) -> None:
        token = headers_for(make_user())["Authorization"].removeprefix("Bearer ")
        headers = (
            {"Authorization": authorization.format(token=token)}
            if authorization is not None
            else {}
        )

        response = client.request(*UNDECLARED, headers=headers)

        assert response.status_code == 401
        assert response.json()["detail"] == "not_authenticated"

    @pytest.mark.parametrize("scheme", ["Bearer", "bearer"])
    def test_identifies_the_user_of_a_valid_bearer(
        self,
        client: TestClient,
        make_user: MakeUser,
        headers_for: HeadersFor,
        scheme: str,
    ) -> None:
        user = make_user()
        token = headers_for(user)["Authorization"].removeprefix("Bearer ")

        response = client.request(
            *UNDECLARED, headers={"Authorization": f"{scheme} {token}"}
        )

        assert response.status_code == 200
        assert response.json()["username"] == user.username

    def test_reads_the_credential_of_any_http_connection(self) -> None:
        probe = FastAPI()

        @probe.websocket("/credential")
        async def credential(
            websocket: WebSocket, token: str | None = Depends(oauth2_scheme)
        ) -> None:
            await websocket.accept()
            await websocket.send_json(token)

        with TestClient(probe).websocket_connect(
            "/credential", headers={"Authorization": "Bearer opaque"}
        ) as connection:
            assert connection.receive_json() == "opaque"


class TestAllowScopedApiKey:
    @pytest.mark.parametrize(
        ("access", "route", "status"),
        [
            pytest.param(ApiKeyAccess.LIBRARY_READ, LIBRARY_READ, 200, id="read-read"),
            pytest.param(ApiKeyAccess.LIBRARY_READ, LIBRARY_EDIT, 403, id="read-edit"),
            pytest.param(
                ApiKeyAccess.LIBRARY_READ, LIBRARY_UPLOAD, 403, id="read-upload"
            ),
            pytest.param(
                ApiKeyAccess.LIBRARY_UPLOAD, LIBRARY_UPLOAD, 422, id="upload-upload"
            ),
            pytest.param(
                ApiKeyAccess.LIBRARY_UPLOAD, LIBRARY_EDIT, 403, id="upload-edit"
            ),
            pytest.param(ApiKeyAccess.LIBRARY_EDIT, LIBRARY_EDIT, 404, id="edit-edit"),
            pytest.param(
                ApiKeyAccess.LIBRARY_EDIT, LIBRARY_UPLOAD, 403, id="edit-upload"
            ),
            pytest.param(
                ApiKeyAccess.LIBRARY_WRITE, LIBRARY_UPLOAD, 422, id="write-upload"
            ),
            pytest.param(
                ApiKeyAccess.SLICER_PRINT, LIBRARY_UPLOAD, 422, id="slicer-upload"
            ),
            pytest.param(
                ApiKeyAccess.SLICER_PRINT, LIBRARY_EDIT, 403, id="slicer-edit"
            ),
            pytest.param(
                ApiKeyAccess.SLICER_PRINT, PRINTER_READ, 403, id="slicer-printer-route"
            ),
            pytest.param(
                ApiKeyAccess.SLICER_PRINT,
                ADMINISTRATION,
                403,
                id="slicer-administration-route",
            ),
            pytest.param(ApiKeyAccess.LIBRARY_WRITE, UNDECLARED, 403, id="undeclared"),
            pytest.param(
                ApiKeyAccess.LIBRARY_WRITE, PRINTER_READ, 403, id="printer-route"
            ),
            pytest.param(
                ApiKeyAccess.LIBRARY_WRITE,
                ADMINISTRATION,
                403,
                id="administration-route",
            ),
        ],
    )
    def test_limits_a_library_key_to_declared_operations(
        self,
        client: TestClient,
        db_session: Session,
        make_user: MakeUser,
        access: ApiKeyAccess,
        route: tuple[str, str],
        status: int,
    ) -> None:
        user = make_user(superuser=True)
        assert user.id is not None
        _, raw_key = create_api_key(db_session, user.id, "Script", access=access)
        method, path = route

        response = client.request(
            method,
            path,
            headers={"Authorization": f"Bearer {raw_key}"},
            json={"name": "Renamed"} if route == LIBRARY_EDIT else None,
        )

        assert response.status_code == status, response.text
        if status == 403:
            assert response.json()["detail"] == "api_key_permission_denied"

    @pytest.mark.parametrize(
        ("route", "status", "detail"),
        [
            pytest.param(LIBRARY_READ, 401, "invalid_api_key", id="declared"),
            pytest.param(UNDECLARED, 403, "api_key_permission_denied", id="undeclared"),
        ],
    )
    def test_refuses_an_unknown_library_key(
        self, client: TestClient, route: tuple[str, str], status: int, detail: str
    ) -> None:
        """An undeclared route answers the same whether or not the key exists."""
        response = client.request(
            *route, headers={"Authorization": "Bearer psm_unknown"}
        )

        assert response.status_code == status
        assert response.json()["detail"] == detail


class TestEndpointDeclarations:
    @pytest.mark.parametrize(
        "declare",
        [
            pytest.param(allow_scoped_api_key(ApiKeyOperation.READ), id="library"),
            pytest.param(
                allow_mcp_printer_operation(McpPrinterOperation.READ), id="printer"
            ),
            pytest.param(allow_mcp_administration, id="administration"),
        ],
    )
    def test_returns_the_declared_endpoint_itself(
        self, declare: Callable[[Callable[[int], int]], Callable[[int], int]]
    ) -> None:
        def endpoint(value: int) -> int:
            return value

        assert declare(endpoint) is endpoint

    @pytest.mark.parametrize("wrapped", [True, False], ids=["wrapped", "wrapping"])
    def test_reaches_the_routed_callable_in_either_decorator_order(
        self,
        app: FastAPI,
        db_session: Session,
        make_user: MakeUser,
        wrapped: bool,
    ) -> None:
        user = make_user()
        assert user.id is not None
        _, raw_key = create_api_key(
            db_session, user.id, "Script", access=ApiKeyAccess.LIBRARY_READ
        )
        declare = allow_scoped_api_key(ApiKeyOperation.READ)

        def endpoint(user: User | None = Depends(get_current_user)) -> str | None:
            return user.username if user is not None else None

        probe = FastAPI()
        probe.get("/probe")(
            bounded_command(declare(endpoint))
            if wrapped
            else declare(bounded_command(endpoint))
        )

        response = TestClient(probe).get(
            "/probe", headers={"Authorization": f"Bearer {raw_key}"}
        )

        assert response.status_code == 200, response.text
        assert response.json() == user.username


class TestDelegatedMcpIdentity:
    @pytest.mark.parametrize(
        ("grant", "route", "status"),
        [
            pytest.param(
                {"operations": {ApiKeyOperation.READ}}, LIBRARY_READ, 200, id="read"
            ),
            pytest.param(
                {"operations": {ApiKeyOperation.EDIT}}, LIBRARY_EDIT, 404, id="edit"
            ),
            pytest.param(
                {"operations": {ApiKeyOperation.UPLOAD}},
                LIBRARY_UPLOAD,
                422,
                id="upload",
            ),
            pytest.param(
                {"operations": {ApiKeyOperation.READ}},
                LIBRARY_EDIT,
                403,
                id="read-cannot-edit",
            ),
            pytest.param(
                {"printer_operations": {McpPrinterOperation.READ}},
                PRINTER_READ,
                200,
                id="printer-read",
            ),
            pytest.param(
                {"printer_operations": {McpPrinterOperation.READ}},
                PRINTER_CONTROL,
                403,
                id="printer-read-cannot-control",
            ),
            pytest.param(
                {"printer_operations": {McpPrinterOperation.QUEUE}},
                PRINTER_CONTROL,
                403,
                id="queue-cannot-control",
            ),
            pytest.param(
                {"printer_operations": {McpPrinterOperation.CONTROL}},
                PRINTER_CONTROL,
                404,
                id="control",
            ),
            pytest.param(
                {"operations": {ApiKeyOperation.READ}},
                PRINTER_READ,
                403,
                id="library-read-is-not-printer-read",
            ),
            pytest.param(
                {"printer_operations": {McpPrinterOperation.READ}},
                LIBRARY_READ,
                403,
                id="printer-read-is-not-library-read",
            ),
            pytest.param(
                {"administration": True}, ADMINISTRATION, 200, id="administration"
            ),
            pytest.param(
                {
                    "operations": set(ApiKeyOperation),
                    "printer_operations": set(McpPrinterOperation),
                },
                ADMINISTRATION,
                403,
                id="administration-withheld",
            ),
            pytest.param(
                {
                    "operations": set(ApiKeyOperation),
                    "printer_operations": set(McpPrinterOperation),
                    "administration": True,
                },
                UNDECLARED,
                403,
                id="undeclared",
            ),
        ],
    )
    def test_limits_a_connection_to_declared_operations(
        self,
        client: TestClient,
        make_user: MakeUser,
        grant: dict,
        route: tuple[str, str],
        status: int,
    ) -> None:
        """Library and printer reads share the value "read", yet stay separate."""
        method, path = route

        with _delegated(make_user(superuser=True), **grant):
            response = client.request(
                method,
                path,
                json={"name": "Renamed"} if route == LIBRARY_EDIT else None,
            )

        assert response.status_code == status, response.text
        if status == 403:
            assert response.json()["detail"] == "mcp_permission_denied"

    def test_a_bearer_cannot_widen_a_connection(
        self, client: TestClient, auth_headers: dict[str, str], make_user: MakeUser
    ) -> None:
        with _delegated(make_user(superuser=True), operations={ApiKeyOperation.READ}):
            response = client.request(*UNDECLARED, headers=auth_headers)

        assert response.status_code == 403
        assert response.json()["detail"] == "mcp_permission_denied"


class TestRequireAuth:
    def test_require_auth_rejects_authenticated_user_without_write_scope(self) -> None:
        user = user_config("reader")

        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(require_auth(user, {"scope": "read"}))

        assert exc_info.value.status_code == 401
        assert exc_info.value.detail == "insufficient_scope"


class TestUser:
    def test_current_user_rejects_missing_or_non_numeric_subject(
        self,
        db_session: Session,
    ) -> None:
        assert get_current_user({"scope": "read"}, db_session) is None
        assert get_current_user({"sub": "not-an-id"}, db_session) is None
