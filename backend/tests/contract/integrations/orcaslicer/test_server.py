"""Explains every way a real connection to PrintStash can fail.

Each answer reaches the plugin over a socket. The user reads the outcome in the tab, so
"wrong password" and "the server is off" may not end up as the same message, and only
what can get better by itself may be tried again.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from tests.fakes.orca_host import OrcaHost, orca_host
from tests.fakes.server import start_server

PROVIDERS = "/api/v1/auth/providers"
VERSION = "/slicer/api/version"
UPLOAD = "/slicer/api/files/local"
LOGIN = "/api/v1/auth/login"
KEYS = "/api/v1/auth/api-keys"
JOB = "/api/v1/jobs/job"
COLLECTIONS = "/api/v1/collections/search"


class PrintStash:
    """Answers like PrintStash until a test sets another reply for a path."""

    def __init__(self) -> None:
        self.received: list[tuple[str, dict[str, str], bytes]] = []
        self.replies: dict[str, Response] = {
            PROVIDERS: JSONResponse({"oidc_enabled": False}),
            VERSION: JSONResponse({"text": "OctoPrint (PrintStash)"}),
            LOGIN: JSONResponse({"access_token": "session"}),
            KEYS: JSONResponse({"api_key": "new-key"}),
            UPLOAD: JSONResponse({"printstash": {"job_id": "job"}}, 201),
            JOB: JSONResponse({"state": "completed", "model_id": 7}),
            COLLECTIONS: JSONResponse(
                {"items": [{"path": "parts", "display_path": "Parts"}]}
            ),
        }

    async def answer(self, request: Request) -> Response:
        body = await request.body()
        self.received.append((request.url.path, dict(request.headers), body))
        return self.replies.get(request.url.path, Response(status_code=404))


@pytest.fixture
def orca(tmp_path) -> Iterator[OrcaHost]:
    with orca_host(tmp_path) as host:
        yield host


@pytest.fixture
def printstash() -> PrintStash:
    return PrintStash()


@pytest.fixture
def server(orca, printstash):
    running = start_server(
        Starlette(
            routes=[Route("/{path:path}", printstash.answer, methods=["GET", "POST"])]
        )
    )
    module = orca.plugin.server
    try:
        yield module.Server(module.parse_address(running.base_url), "key")
    finally:
        running.stop()


@pytest.fixture
def refusal(orca):
    """The problem a call ends in."""

    def of(call, *args) -> str:
        with pytest.raises(orca.plugin.server.ServerError) as refused:
            call(*args)
        return refused.value.problem.name

    return of


@pytest.fixture
def upload(server, gcode_file):
    return lambda: server.upload(gcode_file, "cube.gcode", "parts", lambda _: None)


@pytest.fixture
def gcode_file(tmp_path):
    file = tmp_path / "cube.gcode"
    file.write_bytes(b"G28\n" * 200_000)
    return file


class TestFind:
    def test_accepts_a_printstash(self, server):
        assert server.find() is server

    @pytest.mark.parametrize(
        ("reply", "problem"),
        [
            pytest.param(Response("<html>"), "NOT_PRINTSTASH", id="a-web-page"),
            pytest.param(JSONResponse([]), "NOT_PRINTSTASH", id="another-api"),
            pytest.param(Response(status_code=404), "NOT_PRINTSTASH", id="missing"),
            pytest.param(Response(status_code=502), "UNREACHABLE", id="starting"),
        ],
    )
    def test_explains_what_it_found_instead(
        self, server, printstash, refusal, reply, problem
    ):
        printstash.replies[PROVIDERS] = reply

        assert refusal(server.find) == problem

    def test_follows_a_redirect_on_the_same_host(self, server, printstash):
        printstash.replies["/old" + PROVIDERS] = Response(
            status_code=308, headers={"Location": f"{server.address}{PROVIDERS}"}
        )
        typed = type(server.address)("http", "127.0.0.1", server.address.port, "/old")

        assert type(server)(typed).find().address == server.address

    def test_does_not_follow_a_redirect_to_another_host(
        self, server, printstash, refusal
    ):
        printstash.replies[PROVIDERS] = Response(
            status_code=302, headers={"Location": f"http://example.com{PROVIDERS}"}
        )

        assert refusal(server.find) == "ADDRESS_MOVED"

    def test_explains_a_server_that_is_off(self, orca, refusal):
        module = orca.plugin.server

        off = module.Server(module.parse_address("127.0.0.1:1"))

        assert refusal(off.find) == "UNREACHABLE"

    def test_explains_a_connection_the_user_did_not_allow(self, orca, server, refusal):
        orca.allows = False

        assert refusal(server.find) == "PERMISSION"


class TestSignIn:
    def test_asks_for_a_key_that_can_only_upload(self, server, printstash):
        assert server.sign_in("ana", "secret", "OrcaSlicer desk") == "new-key"

        assert b'"access": "library_upload"' in printstash.received[-1][2]

    @pytest.mark.parametrize(
        ("path", "status", "problem"),
        [
            pytest.param(LOGIN, 401, "SIGN_IN_REFUSED", id="wrong-password"),
            pytest.param(LOGIN, 429, "TOO_MANY_ATTEMPTS", id="too-many"),
            pytest.param(LOGIN, 500, "UNREACHABLE", id="error-signing-in"),
            pytest.param(KEYS, 503, "UNREACHABLE", id="error-making-the-key"),
            pytest.param(KEYS, 422, "TOO_OLD", id="no-upload-keys-yet"),
            pytest.param(KEYS, 403, "REFUSED", id="keys-not-allowed"),
        ],
    )
    def test_explains_a_refusal(
        self, server, printstash, refusal, path, status, problem
    ):
        printstash.replies[path] = JSONResponse({}, status)

        assert refusal(server.sign_in, "ana", "secret", "OrcaSlicer") == problem


class TestCheckKey:
    @pytest.mark.parametrize(
        ("reply", "problem"),
        [
            pytest.param(Response(status_code=401), "KEY_REFUSED", id="revoked"),
            pytest.param(Response(status_code=404), "TOO_OLD", id="no-slicer-api"),
            pytest.param(Response("<html>"), "TOO_OLD", id="web-page-instead"),
            pytest.param(Response(status_code=429), "TOO_MANY_ATTEMPTS", id="limited"),
            pytest.param(Response(status_code=503), "UNREACHABLE", id="starting"),
        ],
    )
    def test_explains_a_refusal(self, server, printstash, refusal, reply, problem):
        printstash.replies[VERSION] = reply

        assert refusal(server.check_key) == problem


class TestCollections:
    def test_lists_them_by_the_name_people_see(self, server):
        found = [(item.path, item.label) for item in server.collections("pa")]

        assert found == [("parts", "Parts")]

    def test_explains_a_refusal(self, server, printstash, refusal):
        printstash.replies[COLLECTIONS] = JSONResponse({}, 403)

        assert refusal(server.collections, "") == "REFUSED"


class TestUpload:
    def test_sends_the_whole_file(self, upload, printstash, gcode_file):
        assert upload() == "job"

        assert gcode_file.read_bytes() in printstash.received[-1][2]

    def test_reports_its_progress_to_the_end(self, server, gcode_file):
        shares: list[float] = []

        server.upload(gcode_file, "cube.gcode", "", shares.append)

        assert shares == sorted(shares)
        assert shares[-1] == 1.0

    def test_keeps_a_hostile_name_inside_its_field(
        self, server, printstash, gcode_file
    ):
        name = 'a"\r\nX-Injected: 1.gcode'

        server.upload(gcode_file, name, "", lambda _: None)

        assert b'filename="a%22  X-Injected: 1.gcode"' in printstash.received[-1][2]

    @pytest.mark.parametrize(
        ("status", "problem"),
        [
            pytest.param(401, "KEY_REFUSED", id="revoked"),
            pytest.param(413, "TOO_LARGE", id="too-large"),
            pytest.param(429, "TOO_MANY_ATTEMPTS", id="limited"),
            pytest.param(503, "UNREACHABLE", id="starting"),
            pytest.param(400, "REFUSED", id="refused"),
        ],
    )
    def test_explains_a_refusal(self, upload, printstash, refusal, status, problem):
        printstash.replies[UPLOAD] = JSONResponse({}, status)

        assert refusal(upload) == problem

    def test_repeats_the_reason_printstash_gives(self, orca, upload, printstash):
        printstash.replies[UPLOAD] = Response("Not a G-code file", 400)

        with pytest.raises(orca.plugin.server.ServerError) as refused:
            upload()

        assert refused.value.detail == "Not a G-code file"

    def test_explains_a_copy_that_is_gone(self, upload, refusal, gcode_file):
        gcode_file.unlink()

        assert refusal(upload) == "FILE_MISSING"


class TestJob:
    @pytest.mark.parametrize(
        ("job", "finished"),
        [
            pytest.param({"state": "running"}, (False, None), id="running"),
            pytest.param(
                {"state": "completed", "model_id": 7}, (True, 7), id="completed"
            ),
        ],
    )
    def test_follows_the_import(self, server, printstash, job, finished):
        printstash.replies[JOB] = JSONResponse(job)

        followed = server.job("job")

        assert (followed.finished, followed.model_id) == finished

    @pytest.mark.parametrize(
        ("reply", "problem"),
        [
            pytest.param(
                JSONResponse({"state": "failed"}), "IMPORT_FAILED", id="failed"
            ),
            pytest.param(Response(status_code=404), "IMPORT_FAILED", id="forgotten"),
            pytest.param(Response(status_code=401), "KEY_REFUSED", id="revoked"),
            pytest.param(Response(status_code=500), "UNREACHABLE", id="error"),
        ],
    )
    def test_explains_an_import_that_did_not_end(
        self, server, printstash, refusal, reply, problem
    ):
        printstash.replies[JOB] = reply

        assert refusal(server.job, "job") == problem
