"""Explains every way a real connection to PrintStash can fail.

Each answer reaches the plugin over a socket. The user reads the outcome in the tab, so
"wrong password" and "the server is off" may not end up as the same message, and only
what can get better by itself may be tried again.
"""

from __future__ import annotations

import json
import re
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
MODELS = "/api/v1/models/page"
MODEL = "/api/v1/models/7"
HISTORY = "/api/v1/plate-history"
DOWNLOAD = "/api/v1/files/1/download"
PROJECT = "/api/v1/files/40/project"


class PrintStash:
    """Answers like PrintStash until a test sets another reply for a path."""

    def __init__(self) -> None:
        self.received: list[tuple[str, dict[str, str], bytes]] = []
        self.queries: list[str] = []
        self.replies: dict[str, Response] = {
            PROVIDERS: JSONResponse({"oidc_enabled": False}),
            VERSION: JSONResponse({"text": "OctoPrint (PrintStash)"}),
            LOGIN: JSONResponse({"access_token": "session"}),
            KEYS: JSONResponse({"api_key": "new-key"}),
            UPLOAD: JSONResponse({"printstash": {"job_id": "job"}}, 201),
            JOB: JSONResponse({"state": "completed", "model_id": 7, "file_id": 40}),
            MODELS: JSONResponse(
                {"items": [{"id": 7, "name": "Bracket"}], "total": 31}
            ),
            HISTORY: JSONResponse({"parts": [{"match": "not_found"}]}),
            DOWNLOAD: Response(b"solid bracket"),
            PROJECT: JSONResponse({"size_bytes": 7}),
            COLLECTIONS: JSONResponse(
                {"items": [{"path": "parts", "display_path": "Parts"}]}
            ),
        }

    async def answer(self, request: Request) -> Response:
        body = await request.body()
        self.received.append((request.url.path, dict(request.headers), body))
        self.queries.append(request.url.query)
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
            routes=[
                Route("/{path:path}", printstash.answer, methods=["GET", "POST", "PUT"])
            ]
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
def upload(orca, server, gcode_file):
    def send(progress=lambda _: None, **about):
        named = {"name": "cube.gcode", **about}
        return server.upload(
            orca.plugin.server.Upload(file=gcode_file, **named), progress
        )

    return send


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

    def test_reports_its_progress_to_the_end(self, upload):
        shares: list[float] = []

        upload(shares.append)

        assert shares == sorted(shares)
        assert shares[-1] == 1.0

    def test_says_what_it_knows_about_the_file(self, upload, printstash):
        upload(
            collection="parts",
            sources=({"name": "cube.stl", "file_id": 1},),
            label="Strong",
            notes="Brim 5 mm",
        )

        body = printstash.received[-1][2].decode()
        fields = dict(re.findall(r'name="(\w+)"\r\n\r\n(.*)\r\n', body))
        assert json.loads(fields.pop("sources")) == [{"name": "cube.stl", "file_id": 1}]
        assert fields == {
            "path": "parts",
            "print": "false",
            "revision_label": "Strong",
            "revision_notes": "Brim 5 mm",
        }

    def test_keeps_a_hostile_name_inside_its_field(self, upload, printstash):
        upload(name='a"\r\nX-Injected: 1.gcode')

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
            pytest.param({"state": "running"}, (False, None, None), id="running"),
            pytest.param(
                {"state": "completed", "model_id": 7, "file_id": 40},
                (True, 7, 40),
                id="completed",
            ),
        ],
    )
    def test_follows_the_import(self, server, printstash, job, finished):
        printstash.replies[JOB] = JSONResponse(job)

        followed = server.job("job")

        assert (followed.finished, followed.model_id, followed.file_id) == finished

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


class TestModels:
    def test_lists_the_newest_first(self, server, printstash):
        [model], total = server.models("", 24)

        assert (model.id, model.name, total) == (7, "Bracket", 31)
        assert printstash.queries[-1] == "limit=24&sort=date-desc"

    def test_puts_the_best_match_first_in_a_search(self, server, printstash):
        server.models("wall bracket", 24)

        assert printstash.queries[-1] == "limit=24&sort=relevance&q=wall+bracket"

    @pytest.mark.parametrize(
        ("reply", "problem"),
        [
            pytest.param(Response(status_code=401), "KEY_REFUSED", id="revoked"),
            pytest.param(Response(status_code=429), "TOO_MANY_ATTEMPTS", id="limited"),
            pytest.param(Response(status_code=503), "UNREACHABLE", id="starting"),
            pytest.param(
                JSONResponse({"detail": "Not Found"}, 404), "TOO_OLD", id="old"
            ),
            pytest.param(JSONResponse({"items": 5}), "TOO_OLD", id="another-shape"),
        ],
    )
    def test_explains_a_refusal(self, server, printstash, refusal, reply, problem):
        printstash.replies[MODELS] = reply

        assert refusal(server.models, "", 24) == problem


class TestThumbnail:
    def test_gives_the_picture(self, server, printstash):
        printstash.replies["/api/v1/models/7/cover/content"] = Response(b"picture")

        assert server.thumbnail("/api/v1/models/7/cover/content") == b"picture"

    def test_never_sends_the_key_elsewhere(self, server, printstash):
        assert server.thumbnail("//example.com/picture") == b""

        assert printstash.received == []


class TestSources:
    def test_offers_what_orca_opens_of_the_current_design(self, server, printstash):
        def file(id_: int, kind: str, version: int) -> dict[str, object]:
            return {
                "id": id_,
                "original_filename": f"{id_}.{kind}",
                "size_bytes": 5,
                "file_type": kind,
                "design_version_id": version,
            }

        printstash.replies[MODEL] = JSONResponse(
            {
                "active_design_version_id": 2,
                "files": [
                    file(1, "stl", 1),
                    file(2, "stl", 2),
                    file(3, "gcode", 2),
                    file(4, "3mf", 2),
                ],
            }
        )

        assert [source.name for source in server.sources(7)] == ["2.stl", "4.3mf"]

    def test_explains_a_model_that_is_gone(self, server, printstash, refusal):
        printstash.replies[MODEL] = JSONResponse({"detail": "model_not_found"}, 404)

        assert refusal(server.sources, 7) == "GONE"


class TestHistory:
    def test_asks_for_a_full_plate_in_parts_the_server_accepts(
        self, server, printstash
    ):
        parts = server.history([1, 2], [f"{n}.stl" for n in range(20)])

        assert [query.count("=") for query in printstash.queries] == [20, 2]
        assert len(parts) == 2


class TestDownload:
    def test_writes_the_whole_file(self, server, tmp_path):
        target = tmp_path / "models" / "1" / "bracket.stl"

        server.download(DOWNLOAD, target)

        assert target.read_bytes() == b"solid bracket"

    @pytest.mark.parametrize(
        ("reply", "problem"),
        [
            pytest.param(
                JSONResponse({"detail": "file_not_found"}, 404), "GONE", id="deleted"
            ),
            pytest.param(Response(status_code=503), "UNREACHABLE", id="starting"),
        ],
    )
    def test_leaves_nothing_behind_when_it_fails(
        self, server, printstash, refusal, tmp_path, reply, problem
    ):
        printstash.replies[DOWNLOAD] = reply
        target = tmp_path / "bracket.stl"

        assert refusal(server.download, DOWNLOAD, target) == problem
        assert not list(tmp_path.glob("bracket*"))


class TestKeepProject:
    def test_sends_the_whole_project(self, server, printstash, gcode_file):
        server.keep_project(40, gcode_file)

        path, _, body = printstash.received[-1]
        assert path == PROJECT
        assert gcode_file.read_bytes() in body

    def test_explains_a_refusal(self, server, printstash, refusal, gcode_file):
        printstash.replies[PROJECT] = Response(status_code=413)

        assert refusal(server.keep_project, 40, gcode_file) == "TOO_LARGE"
