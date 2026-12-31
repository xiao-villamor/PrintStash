"""What the tab and the panel show, and what they make OrcaSlicer do.

Orca allows starting a program and copying the project on its window thread only, and
calls a plugin there when one of its pages sends a message. The desk therefore asks a
page to send one. The plate can change while PrintStash answers, so late answers are
dropped.
"""

from __future__ import annotations

import base64
import json
import threading
from pathlib import Path

import pytest

from tests.fakes.orca_host import PROJECT, LifecycleEvtCode, slicing_context

CONNECTED = {"url": "http://nas:3000", "username": "ana", "api_key": "private-key"}
REVISION = {"file_id": 40, "revision_number": 3, "has_project": True}
BRACKET = {"id": 7, "name": "Bracket", "revisions": [REVISION]}


class Library:
    """The answers of PrintStash, decided by a test. An exception is raised."""

    def __init__(self, server_module) -> None:
        self.module = server_module
        self.asked: list[tuple[list[int], list[str]]] = []
        self.models_found = [
            server_module.FoundModel(7, "Bracket", "Parts", "/api/v1/t/7", 2)
        ]
        self.files = [server_module.SourceFile(1, "bracket.stl", 5)]
        self.known = {"bracket.stl": BRACKET}
        self.problem: Exception | None = None
        self.limits: list[int] = []
        self.pictures = 0

    def _answer(self, answer):
        if self.problem is not None:
            raise self.problem
        return answer

    def history(self, file_ids, names):
        self.asked.append((file_ids, names))
        parts = [
            {"match": "matched", "file_id": id_, "name": None, "model": BRACKET}
            for id_ in file_ids
        ]
        for name in names:
            model = self.known.get(name)
            about = {"file_id": None, "name": name}
            match = "matched" if model else "not_found"
            parts.append(
                {"match": match, **about, **({"model": model} if model else {})}
            )
        return self._answer(parts)

    def models(self, query, limit):
        self.limits.append(limit)
        return self._answer((self.models_found, 31))

    def thumbnail(self, url):
        self.pictures += 1
        return b"picture"

    def sources(self, model_id):
        return self._answer(self.files)

    def download(self, path, target):
        self._answer(None)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"solid")


@pytest.fixture
def library(orca, monkeypatch):
    library = Library(orca.plugin.server)
    monkeypatch.setattr(orca.plugin.service.Service, "server", lambda _: library)
    return library


@pytest.fixture
def connected(orca, library):
    orca.config = json.dumps(CONNECTED)
    orca.open()
    return orca


@pytest.fixture
def problem(orca):
    server = orca.plugin.server
    return lambda name: server.ServerError(server.Problem[name])


@pytest.fixture
def opened(orca, monkeypatch) -> list[Path]:
    """The files OrcaSlicer was asked to open."""
    files: list[Path] = []

    def open_in_orca(file, second_window):
        if not orca.allows_programs:
            raise PermissionError("The user did not allow it")
        files.append(file)

    monkeypatch.setattr(orca.plugin.launch, "open_in_orca", open_in_orca)
    return files


class TestPanel:
    def test_opens_with_the_first_part(self, connected):
        connected.put_on_plate("bracket.stl", "/home/ana/bracket.stl")

        plate = connected.panels[0].last()
        assert (plate["state"], plate["models"]) == ("ready", [BRACKET])

    def test_opens_over_an_empty_plate_at_startup(self, connected):
        connected.page.get_icon()

        connected.page.get_icon()

        (panel,) = connected.panels
        assert panel.last() == {"type": "plate", "state": "empty"}

    def test_stays_closed_until_connected(self, orca):
        orca.open()

        orca.put_on_plate("bracket.stl")

        assert orca.panels == []

    def test_says_the_plate_is_empty(self, connected):
        connected.put_on_plate("bracket.stl")
        connected.plate.clear()

        connected.fire("ObjectDeleted")

        assert connected.panels[0].last()["state"] == "empty"

    def test_names_what_printstash_does_not_know(self, connected):
        connected.put_on_plate("Cube", "/home/ana/new.stl")

        assert connected.panels[0].last()["not_found"] == ["Cube"]

    def test_explains_why_it_has_no_answer(self, connected, library, problem):
        library.problem = problem("UNREACHABLE")

        connected.put_on_plate("bracket.stl")

        plate = connected.panels[0].last()
        assert (plate["state"], plate["problem"]) == ("problem", "unreachable")

    def test_asks_again_when_the_user_wants(self, connected, library, problem):
        library.problem = problem("UNREACHABLE")
        connected.put_on_plate("bracket.stl")
        library.problem = None

        connected.panels[0].on_message({"type": "retry"})

        assert connected.panels[0].last()["state"] == "ready"

    @pytest.mark.parametrize("event", ["ObjectChanged", "SlicingJobComplete"])
    def test_does_not_ask_twice_about_the_same_plate(self, connected, library, event):
        connected.put_on_plate("bracket.stl")

        connected.fire(event)

        assert len(library.asked) == 1

    def test_drops_an_answer_about_an_older_plate(
        self, connected, orca, library, monkeypatch
    ):
        waiting: list = []
        monkeypatch.setattr(orca.plugin.launch, "in_background", waiting.append)
        connected.put_on_plate("bracket.stl")
        connected.put_on_plate("cube.stl")
        older, newer = waiting

        newer()
        older()

        assert library.asked == [([], ["bracket.stl", "cube.stl"])]

    def test_stays_closed_once_the_user_closes_it(self, connected):
        connected.put_on_plate("bracket.stl")

        connected.panels[0].close()
        connected.put_on_plate("cube.stl")

        assert len(connected.panels) == 1
        assert json.loads(connected.config)["panel"] is False

    def test_opens_again_from_the_tab(self, connected):
        connected.put_on_plate("bracket.stl")
        connected.panels[0].close()

        connected.page.on_message({"type": "switch", "name": "panel", "on": True})

        assert connected.panels[1].last()["state"] == "ready"

    @pytest.mark.parametrize(
        "message",
        [
            pytest.param({"type": "switch", "name": "panel", "on": False}, id="off"),
            pytest.param({"type": "disconnect"}, id="disconnected"),
        ],
    )
    def test_closes_from_the_tab(self, connected, message):
        connected.put_on_plate("bracket.stl")

        connected.page.on_message(message)

        assert not connected.panels[0].is_open

    def test_comes_back_after_connecting_again(self, connected):
        connected.put_on_plate("bracket.stl")
        connected.page.on_message({"type": "disconnect"})
        connected.plugin.desk.service.settings = connected.plugin.service.Settings(
            **CONNECTED
        )

        connected.page.on_message({"type": "refresh"})

        assert connected.panels[-1].is_open

    def test_tells_a_page_that_loads_late_what_it_missed(self, connected):
        connected.put_on_plate("bracket.stl")
        panel = connected.panels[0]
        panel.last()

        panel.on_message({"type": "refresh"})

        assert panel.last()["state"] == "ready"

    @pytest.mark.parametrize(
        "message",
        [
            pytest.param(None, id="nothing"),
            pytest.param({"type": "view", "id": "7"}, id="wrong-type"),
            pytest.param({"type": "errand", "token": "unknown"}, id="unknown-errand"),
        ],
    )
    def test_ignores_a_message_it_does_not_know(self, connected, message, monkeypatch):
        monkeypatch.setattr("sys.platform", "darwin")
        connected.put_on_plate("bracket.stl")

        connected.panels[0].on_message(message)

        assert connected.panels[0].is_open


class TestNote:
    def test_goes_with_the_next_export(self, connected, gcode):
        connected.put_on_plate("bracket.stl")
        panel = connected.panels[0]
        panel.on_message({"type": "note", "label": "Strong", "notes": "Brim 5 mm"})

        step = connected.capabilities[1]()
        step.execute(slicing_context(gcode, "bracket.gcode"))

        [export] = connected.plugin.desk.service.outbox.all()
        assert (export.label, export.notes) == ("Strong", "Brim 5 mm")
        assert panel.last("note") == {"type": "note", "label": "", "notes": ""}

    def test_is_hidden_while_nothing_is_saved(self, connected):
        connected.put_on_plate("bracket.stl")

        connected.page.on_message({"type": "switch", "name": "saving", "on": False})

        assert connected.panels[0].last("note")["saving"] is False


class TestProject:
    @pytest.fixture
    def exported(self, connected, gcode):
        def export(output_name: str = "bracket.gcode"):
            step = connected.capabilities[1]()
            step.execute(slicing_context(gcode, output_name))
            [export] = connected.plugin.desk.service.outbox.all()
            return export

        return export

    @pytest.fixture
    def outbox(self, connected):
        return connected.plugin.desk.service.outbox

    def test_is_copied_once_orca_wrote_the_gcode(self, connected, exported, outbox):
        export = exported()

        connected.fire("SlicingJobComplete")

        assert outbox.get(export.id).project == "ready"
        assert outbox.project_file(export).read_bytes() == PROJECT

    def test_is_not_copied_after_a_cancelled_export(self, connected, exported, outbox):
        export = exported()

        connected.fire("SlicingJobComplete", LifecycleEvtCode.Warn)

        assert outbox.get(export.id).project == "none"

    def test_never_costs_the_export(self, connected, exported, outbox):
        connected.copies_projects = False
        export = exported()

        connected.fire("SlicingJobComplete")

        stored = outbox.get(export.id)
        assert (stored.state, stored.project) == ("waiting", "failed")

    def test_of_a_bambu_print_is_copied_in_the_window_thread(
        self, connected, exported, outbox, gcode
    ):
        export = exported(str(gcode))
        printing = threading.Thread(
            target=connected.fire,
            args=("PrintJobStarted",),
            kwargs={"about": "Bracket"},
        )
        printing.start()
        printing.join()

        connected.answer_errand()

        stored = outbox.get(export.id)
        assert (stored.name, stored.project) == ("Bracket.gcode", "ready")

    def test_of_a_bambu_print_is_not_copied_too_late(
        self, connected, exported, outbox, gcode, monkeypatch
    ):
        export = exported(str(gcode))
        monkeypatch.setattr(connected.plugin.desk, "errand_lasts", -1.0)
        connected.fire("PrintJobStarted")

        connected.answer_errand()

        assert outbox.get(export.id).project == "none"

    def test_opens_from_the_panel(self, connected, opened):
        connected.put_on_plate("bracket.stl")
        request = {"type": "project", "id": 40, "name": "Revision 3 Strong"}

        connected.panels[0].on_message(request)
        connected.answer_errand()

        assert [file.name for file in opened] == ["Revision 3 Strong.3mf"]
        assert connected.panels[0].last("opening")["state"] == "opened"


class TestFindModels:
    def test_lists_them_before_their_pictures(self, connected):
        connected.page.on_message({"type": "models", "query": "bra"})

        first, second = connected.messages.get(), connected.messages.get()
        assert (first["type"], first["total"], first["items"][0]["name"]) == (
            "models",
            31,
            "Bracket",
        )
        picture = base64.b64encode(b"picture").decode()
        assert second == {
            "type": "picture",
            "id": 7,
            "data": f"data:image/webp;base64,{picture}",
        }

    @pytest.mark.parametrize(
        ("asked", "brought"), [(0, 12), (48, 48), (5000, 200)], ids=str
    )
    def test_brings_as_many_as_asked_within_reason(
        self, connected, library, asked, brought
    ):
        connected.page.on_message({"type": "models", "query": "", "count": asked})

        assert library.limits == [brought]
        assert connected.last_message("models")["most"] == 200

    def test_answers_the_panel_that_asked(self, connected):
        connected.fire("NewProject")
        panel = connected.panels[0]

        panel.on_message({"type": "models", "query": "bra", "count": 12})

        assert panel.last("models")["items"][0]["name"] == "Bracket"
        with pytest.raises(AssertionError, match="no 'models' message"):
            connected.last_message("models")

    def test_asks_for_a_picture_once(self, connected, library):
        connected.page.on_message({"type": "models", "query": ""})
        connected.page.on_message({"type": "models", "query": "bracket"})

        assert library.pictures == 1

    def test_explains_a_refusal(self, connected, library, problem):
        library.problem = problem("KEY_REFUSED")

        connected.page.on_message({"type": "models", "query": ""})

        assert connected.last_message("models")["problem"] == "key_refused"


class TestAddToPlate:
    def test_opens_the_only_file_of_a_model(self, connected, opened):
        connected.page.on_message({"type": "add", "id": 7, "file": 0})
        connected.answer_errand()

        assert [file.name for file in opened] == ["bracket.stl"]
        assert connected.last_message("adding")["state"] == "opened"

    def test_opens_a_model_from_the_panel(self, connected, opened):
        connected.fire("NewProject")
        panel = connected.panels[0]

        panel.on_message({"type": "add", "id": 7, "file": 0})
        connected.answer_errand()

        assert [file.name for file in opened] == ["bracket.stl"]
        assert panel.last("adding")["state"] == "opened"

    def test_the_panel_explains_the_questions_until_dismissed(self, connected):
        connected.fire("NewProject")
        panel = connected.panels[0]

        panel.on_message({"type": "refresh"})
        before = panel.last("note")["tip"]
        panel.on_message({"type": "tip"})
        panel.on_message({"type": "refresh"})

        assert (before, panel.last("note")["tip"]) == (True, False)

    def test_the_part_is_known_by_its_file(self, connected, library, opened):
        connected.page.on_message({"type": "add", "id": 7, "file": 0})
        connected.answer_errand()

        connected.put_on_plate("bracket.stl", opened[0])

        assert library.asked == [([1], [])]

    def test_lets_the_user_choose_between_files(self, connected, library, opened):
        source = library.module.SourceFile
        library.files = [source(1, "body.stl", 5), source(2, "lid.stl", 5)]

        connected.page.on_message({"type": "add", "id": 7, "file": 0})

        answer = connected.last_message("adding")
        assert answer["state"] == "choose"
        assert [file["name"] for file in answer["files"]] == ["body.stl", "lid.stl"]

    def test_opens_the_file_the_user_chose(self, connected, library, opened):
        source = library.module.SourceFile
        library.files = [source(1, "body.stl", 5), source(2, "lid.stl", 5)]

        connected.page.on_message({"type": "add", "id": 7, "file": 2})
        connected.answer_errand()

        assert [file.name for file in opened] == ["lid.stl"]

    def test_says_when_there_is_nothing_to_open(self, connected, library):
        library.files = []

        connected.page.on_message({"type": "add", "id": 7, "file": 0})

        assert connected.last_message("adding")["state"] == "nothing"

    def test_explains_a_file_that_is_gone(self, connected, library, problem):
        library.problem = problem("GONE")

        connected.page.on_message({"type": "add", "id": 7, "file": 0})

        assert connected.last_message("adding")["problem"] == "gone"

    def test_says_so_when_the_user_does_not_allow_it(self, connected, opened):
        connected.allows_programs = False

        connected.page.on_message({"type": "add", "id": 7, "file": 0})
        connected.answer_errand()

        assert connected.last_message("adding")["problem"] == "not_allowed"
