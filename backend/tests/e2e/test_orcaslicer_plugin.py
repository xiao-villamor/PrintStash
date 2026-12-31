"""E2E: connect OrcaSlicer once, and every export is in the library from then on.

The shipped plugin runs with its own threads against the real app on a real port. Orca
is the only stand-in: see ``tests/fakes/orca_host.py``.
"""

from __future__ import annotations

import queue
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
import pytest_asyncio

from app.db.session import get_session_factory, override_session_factory
from app.main import app
from tests.e2e._jobs import settle
from tests.factories import build_collection, build_user
from tests.factories.identity import PASSWORD, bearer
from tests.fakes.orca_host import PROJECT, OrcaHost, orca_host, slicing_context
from tests.fakes.server import start_server

pytestmark = pytest.mark.asyncio

STEP = '"Save to PrintStash"'


@pytest_asyncio.fixture
async def address(api) -> AsyncIterator[str]:
    """The app on a port. Its thread starts without this test's database."""
    database = get_session_factory()

    async def on_this_database(scope, receive, send) -> None:
        override_session_factory(database)
        await app(scope, receive, send)

    server = start_server(on_this_database)
    try:
        yield server.base_url
    finally:
        server.stop()


@pytest.fixture
def owner(e2e_db, superuser_headers):
    return build_user(e2e_db, "ana", superuser=True)


@pytest.fixture
def orca(tmp_path) -> Iterator[OrcaHost]:
    with orca_host(tmp_path / "plugin_data") as host:
        yield host


@pytest.fixture
def connected(orca, address, owner) -> OrcaHost:
    """Orca after its user typed the address, the username and the password."""
    page, _ = orca.open()
    page.on_message(
        {
            "type": "connect",
            "url": address,
            "username": owner.username,
            "password": PASSWORD,
            "key": "",
        }
    )
    state = orca.wait_for(lambda m: m["type"] == "state" and not m["connecting"])
    assert state["connected"], state["problem"]
    return orca


def in_state(wanted: str):
    return lambda message: any(
        export["state"] == wanted for export in message.get("exports", [])
    )


async def add_model(api, owner, name: str, content: bytes) -> int:
    """A Model whose file is called like the file of every other one."""
    sent = await api.post(
        "/api/v1/ingest/model",
        data={"model_name": name},
        files={"file": ("bracket.stl", content)},
        headers=bearer(owner),
    )
    assert sent.status_code == 202, sent.text
    settle()
    job = await api.get(f"/api/v1/jobs/{sent.json()['job_id']}", headers=bearer(owner))
    return job.json()["model_id"]


class TestOrcaSlicerPlugin:
    async def test_saves_an_export_in_the_chosen_collection(
        self, api, connected, owner, e2e_db, tmp_path
    ):
        build_collection(e2e_db, "Brackets")
        page = connected.plugin.desk.page
        step = connected.capabilities[1]()
        page.on_message({"type": "collections", "query": "brack"})
        found = connected.wait_for(lambda m: m["type"] == "collections")
        page.on_message({"type": "collection", **found["items"][0]})
        gcode = tmp_path / "plate.gcode"
        gcode.write_text("; printing object bracket.stl id:0 copy 0\nG28\n")

        step.execute(slicing_context(gcode, "bracket.gcode"))
        connected.wait_for(in_state("filing"))
        settle()
        connected.wait_for(in_state("saved"))

        models = await api.get("/api/v1/models", headers=bearer(owner))
        saved = models.json()[0]
        assert (saved["name"], saved["collection"]) == ("bracket", "brackets")

    async def test_returns_a_library_part_to_its_model_with_the_project(
        self, api, connected, owner, e2e_db, tmp_path, monkeypatch
    ):
        rivals = [
            await add_model(api, owner, name, bytes([80 + index]) * 100)
            for index, name in enumerate(("Left bracket", "Right bracket"))
        ]
        opened = queue.Queue[Path]()
        monkeypatch.setattr(
            connected.plugin.launch, "open_in_orca", lambda file, _: opened.put(file)
        )
        page = connected.plugin.desk.page
        step = connected.capabilities[1]()
        gcode = tmp_path / "plate.gcode"
        gcode.write_text("; printing object bracket.stl id:0 copy 0\nG28\n")

        page.on_message({"type": "add", "id": rivals[1], "file": 0})
        connected.answer_errand()
        connected.put_on_plate("bracket.stl", opened.get(timeout=10))
        panel = connected.panels[0]
        panel.on_message({"type": "note", "label": "Strong", "notes": "Brim 5 mm"})
        step.execute(slicing_context(gcode, "bracket.gcode"))
        connected.fire("SlicingJobComplete")
        connected.wait_for(in_state("filing"))
        settle()
        connected.wait_for(
            lambda message: any(
                export["project"] == "saved" for export in message.get("exports", [])
            )
        )

        plate = await api.get(
            "/api/v1/plate-history",
            params={"file_id": connected.plugin.desk.service.outbox.all()[0].file_id},
            headers=bearer(owner),
        )
        [part] = plate.json()["parts"]
        [revision] = part["model"]["revisions"]
        assert part["model"]["id"] == rivals[1]
        assert (revision["revision_label"], revision["revision_notes"]) == (
            "Strong",
            "Brim 5 mm",
        )
        project = await api.get(
            f"/api/v1/files/{revision['file_id']}/project", headers=bearer(owner)
        )
        assert project.content == PROJECT

    async def test_is_still_connected_after_a_restart(self, connected, tmp_path):
        config = connected.config
        connected.plugin.desk.close()

        with orca_host(tmp_path / "plugin_data", config=config) as restarted:
            page, _ = restarted.open()
            page.get_icon()
            page.on_message({"type": "collections", "query": ""})

            answer = restarted.wait_for(lambda m: m["type"] == "collections")
            assert "problem" not in answer
            assert restarted.steps == STEP
