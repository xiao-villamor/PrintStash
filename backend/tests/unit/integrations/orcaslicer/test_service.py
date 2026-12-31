"""Connects once and sends every export, whatever the server does meanwhile.

The first version of the plugin forgot its credentials and lost an export when the
server was off. The connection is stored by Orca itself, and an export is only given up
when trying again cannot help.
"""

from __future__ import annotations

from dataclasses import asdict

import pytest

HOME = "http://nas:3000"


class Orca:
    """What the service asks of Orca, and whether Orca manages to store settings."""

    def __init__(self) -> None:
        self.stored: dict[str, object] = {}
        self.stores = True
        self.told: list[tuple[str, str]] = []

    def save_settings(self, settings):
        if self.stores:
            self.stored = settings
        return self.stores

    def changed(self):
        pass

    def saved(self, export):
        self.told.append(("saved", export.name))

    def failed(self, export):
        self.told.append(("failed", export.name))


class Server:
    """A PrintStash whose answers a test decides. An exception is raised once."""

    def __init__(self, address, key):
        self.address, self.key = address, key

    answers: dict[str, list[object]]
    uploads: list[tuple[str, str]]

    def _answer(self, call, usual):
        planned = self.answers.get(call)
        answer = planned.pop(0) if planned else usual
        if isinstance(answer, Exception):
            raise answer
        return answer

    def find(self):
        self._answer("find", None)
        return self

    def sign_in(self, username, password, key_name):
        return self._answer("sign_in", f"key-of-{username}")

    def check_key(self):
        self._answer("check_key", None)

    def upload(self, file, name, collection, progress):
        progress(0.5)
        self.uploads.append((name, collection))
        return self._answer("upload", "job")

    def job(self, job_id):
        return self._answer("job", self.done)


@pytest.fixture
def host():
    return Orca()


@pytest.fixture
def answers():
    return {}


@pytest.fixture
def uploads():
    return []


@pytest.fixture
def clock():
    return [1000.0]


@pytest.fixture
def make_service(orca, tmp_path, host, answers, uploads, clock):
    server_module = orca.plugin.server

    class Scripted(Server):
        done = server_module.ImportJob(finished=True, model_id=7)

    Scripted.answers, Scripted.uploads = answers, uploads

    def make(**settings):
        return orca.plugin.service.Service(
            tmp_path / "outbox",
            orca.plugin.service.Settings(**settings),
            host,
            Scripted,
            lambda: clock[0],
        )

    return make


@pytest.fixture
def service(make_service):
    return make_service(url=HOME, username="ana", api_key="key", collection="parts")


@pytest.fixture
def error(orca):
    server = orca.plugin.server
    return lambda name, detail="": server.ServerError(server.Problem[name], detail)


class TestSettings:
    def test_reads_back_what_it_stored(self, orca):
        settings = orca.plugin.service.Settings(
            HOME, "ana", "key", "parts", "Parts", saving=False
        )

        assert orca.plugin.service.Settings.read(asdict(settings)) == settings

    @pytest.mark.parametrize(
        "stored",
        [
            pytest.param({}, id="new"),
            pytest.param(None, id="nothing"),
            pytest.param({"url": 5, "api_key": None, "other": "x"}, id="foreign"),
        ],
    )
    def test_starts_ready_to_save_once_connected(self, orca, stored):
        settings = orca.plugin.service.Settings.read(stored)

        assert (settings.connected, settings.saving) == (False, True)


class TestUploadName:
    @pytest.mark.parametrize(
        ("output_name", "content", "name"),
        [
            pytest.param("cube.gcode", b"G28", "cube.gcode", id="plain"),
            pytest.param("/home/ana/cube.gcode", b"G28", "cube.gcode", id="unix-path"),
            pytest.param(
                r"C:\prints\cube.gcode", b"G28", "cube.gcode", id="windows-path"
            ),
            pytest.param("cube.gcode.3mf", b"G28", "cube.gcode", id="gcode-named-3mf"),
            pytest.param(
                "cube.gcode.3mf", b"PK\x03\x04", "cube.gcode.3mf", id="real-3mf"
            ),
            pytest.param("cube", b"G28", "cube.gcode", id="no-extension"),
            pytest.param("cube.bgcode", b"GCDE", "cube.bgcode", id="binary"),
        ],
    )
    def test_names_the_file_after_what_it_is(
        self, orca, tmp_path, output_name, content, name
    ):
        file = tmp_path / "content"
        file.write_bytes(content)

        assert orca.plugin.service.upload_name(output_name, file) == name


class TestConnect:
    def test_stores_the_key_it_got_for_the_password(self, make_service, host):
        make_service().connect("nas:3000", "ana", "secret", "")

        assert host.stored["api_key"] == "key-of-ana"

    def test_never_stores_the_password(self, make_service, host):
        make_service().connect("nas:3000", "ana", "secret", "")

        assert "secret" not in host.stored.values()

    def test_accepts_a_key_made_in_printstash(self, make_service, host):
        make_service().connect("nas:3000", "", "", "pasted")

        assert (host.stored["url"], host.stored["api_key"]) == (HOME, "pasted")

    def test_keeps_the_collection_of_the_same_server(self, service, host):
        service.connect("nas:3000", "ana", "secret", "")

        assert host.stored["collection"] == "parts"

    def test_forgets_the_collection_of_another_server(self, service, host):
        service.connect("workshop:3000", "ana", "secret", "")

        assert host.stored["collection"] == ""

    @pytest.mark.parametrize(
        ("call", "problem"),
        [
            pytest.param("find", "UNREACHABLE", id="server-off"),
            pytest.param("sign_in", "SIGN_IN_REFUSED", id="wrong-password"),
            pytest.param("check_key", "TOO_OLD", id="old-server"),
        ],
    )
    def test_keeps_the_old_connection_when_the_new_one_fails(
        self, service, answers, error, call, problem
    ):
        before = service.settings
        answers[call] = [error(problem)]

        service.connect("workshop:3000", "ana", "secret", "")

        assert service.connect_problem.problem.name == problem
        assert service.settings == before

    def test_says_so_when_orca_does_not_store_the_connection(self, make_service, host):
        host.stores = False
        service = make_service()

        service.connect("nas:3000", "ana", "secret", "")

        assert service.connect_problem.problem.name == "NOT_STORED"
        assert not service.settings.connected

    def test_sends_what_the_old_key_could_not(self, service, answers, error, gcode):
        export = service.export(gcode, "cube.gcode")
        answers["upload"] = [error("KEY_REFUSED")]
        service.step()

        service.connect("nas:3000", "ana", "secret", "")

        assert [pending.id for pending in service.outbox.pending()] == [export.id]


class TestDisconnect:
    def test_forgets_the_key(self, service, host):
        service.disconnect()

        assert host.stored["api_key"] == ""

    def test_leaves_the_address_for_the_next_time(self, service, host):
        service.disconnect()

        assert host.stored["url"] == HOME


class TestStep:
    def test_files_an_export_in_the_chosen_collection(self, service, uploads, gcode):
        service.export(gcode, "cube.gcode")

        service.step()

        assert uploads == [("cube.gcode", "parts")]

    def test_remembers_the_model_it_was_saved_in(self, service, gcode):
        export = service.export(gcode, "cube.gcode")

        service.step()
        service.step()

        saved = service.outbox.get(export.id)
        assert (saved.state, saved.model_id) == ("saved", 7)

    def test_tells_the_user_once_it_is_saved(self, service, host, gcode):
        service.export(gcode, "cube.gcode")

        service.step()
        service.step()

        assert host.told == [("saved", "cube.gcode")]

    def test_waits_while_printstash_works_on_it(self, orca, service, answers, gcode):
        answers["job"] = [orca.plugin.server.ImportJob(finished=False, model_id=None)]
        service.export(gcode, "cube.gcode")
        service.step()
        service.step()

        assert service.step() == 1.0

    def test_does_nothing_without_a_connection(self, make_service, uploads, gcode):
        service = make_service()
        service.export(gcode, "cube.gcode")

        assert service.step() is None
        assert uploads == []

    def test_tries_less_often_the_longer_the_server_is_off(
        self, service, answers, error, clock, gcode
    ):
        service.export(gcode, "cube.gcode")
        answers["upload"] = [error("UNREACHABLE") for _ in range(6)]
        waits = []
        for _ in range(6):
            service.step()
            waits.append(service.step())
            clock[0] += waits[-1]

        assert waits == [15, 60, 300, 900, 900, 900]

    def test_sends_it_when_the_server_is_back(
        self, service, answers, error, clock, gcode
    ):
        export = service.export(gcode, "cube.gcode")
        answers["upload"] = [error("UNREACHABLE")]
        service.step()
        clock[0] += 15

        service.step()
        service.step()

        assert service.outbox.get(export.id).state == "saved"

    def test_warns_only_the_first_time(
        self, service, answers, error, host, clock, gcode
    ):
        service.export(gcode, "cube.gcode")
        answers["upload"] = [error("UNREACHABLE"), error("UNREACHABLE")]
        for _ in range(2):
            service.step()
            clock[0] += 60

        assert host.told == [("failed", "cube.gcode")]

    def test_gives_up_when_trying_again_cannot_help(
        self, service, answers, error, gcode
    ):
        export = service.export(gcode, "cube.gcode")
        answers["upload"] = [error("REFUSED", "Not a G-code file")]

        service.step()

        failed = service.outbox.get(export.id)
        assert (failed.state, failed.detail) == ("failed", "Not a G-code file")
        assert service.step() is None

    def test_uploads_again_what_printstash_could_not_save(
        self, service, answers, error, uploads, gcode
    ):
        export = service.export(gcode, "cube.gcode")
        answers["job"] = [error("IMPORT_FAILED")]
        service.step()
        service.step()

        service.retry(export.id)
        service.step()

        assert len(uploads) == 2

    def test_survives_an_export_removed_during_its_upload(
        self, service, answers, error, gcode
    ):
        export = service.export(gcode, "cube.gcode")
        answers["upload"] = [error("UNREACHABLE")]
        service._host.changed = lambda: service.outbox.remove(export.id)

        service.step()

        assert service.outbox.all() == []


class TestPrintSent:
    def test_saves_the_only_sliced_plate(self, orca, service, gcode):
        sliced = service.sliced(gcode, "cube.gcode")

        service.print_sent("Bracket")

        queued = service.outbox.get(sliced.id)
        assert (queued.name, queued.state) == ("Bracket.gcode", "waiting")

    def test_does_not_guess_between_two_plates(self, service, tmp_path):
        for name in ("one.gcode", "two.gcode"):
            plate = tmp_path / name
            plate.write_text("G28")
            service.sliced(plate, name)

        service.print_sent("Bracket")

        assert service.outbox.pending() == []
