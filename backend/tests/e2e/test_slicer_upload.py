"""E2E: a slicer's own requests put G-code on the right Model, and in the queue.

The requests repeat what each slicer's OctoPrint client writes on the wire, taken
from its source: the header, the field order, the part types and the file names.
No slicer runs here. Sources read:

- OrcaSlicer 52411240 ``src/slic3r/Utils/OctoPrint.cpp`` and ``Http.cpp``
- PrusaSlicer e45e1e9d ``PrintHostOctoPrint.cpp`` and ``LabelObjects.cpp``
- SuperSlicer 98705145 ``src/slic3r/Utils/OctoPrint.cpp``
- Bambu Studio 9d78c04e ``src/slic3r/Utils/OctoPrint.cpp``
- Cura OctoPrint plugin 6f890de2 ``OctoPrintOutputDevice.py``
"""

from __future__ import annotations

from dataclasses import dataclass

import httpx
import pytest
import pytest_asyncio

from app.modules.work.catalog import get_engine
from tests.e2e._jobs import settle
from tests.factories import build_printer
from tests.factories.geometry import tetrahedron

pytestmark = pytest.mark.asyncio

BOUNDARY = "------------------------d74496d66958873e"
OCTET = "application/octet-stream"
MOVES = "G28\nG1 X10 Y10 E1\nG1 X20 Y20 E2\n"
ORCA = f"; printing object bracket.stl id:0 copy 0\n{MOVES}"
PRUSA = (
    '; objects_info = {"objects":[{"name":"bracket.stl","polygon":[[0,0],[1,0],[1,1]]}]}'
    f"\n{MOVES}"
)
CURA = f";MESH:bracket.stl\n{MOVES}"


@dataclass(frozen=True)
class Part:
    name: str
    value: str
    media_type: str | None = None
    filename: str | None = None


@dataclass(frozen=True)
class Slicer:
    """One client: how it tests the connection and how it writes an upload."""

    name: str
    user_agent: str
    gcode: str
    test_path: str = "/api/version"

    def parts(self, *, prints: bool) -> list[Part]:
        gcode = Part("file", self.gcode, OCTET, "bracket_PLA_12m.gcode")
        if self.name == "cura":
            asked = [
                Part("select", "true", "text/plain"),
                Part("print", "true", "text/plain"),
            ]
            return [Part("path", "", "text/plain"), gcode, *(asked if prints else [])]
        asked = Part("print", "true" if prints else "false")
        return [asked, Part("path", ""), gcode]

    def body(self, *, prints: bool) -> bytes:
        written = []
        for part in self.parts(prints=prints):
            head = f'Content-Disposition: form-data; name="{part.name}"'
            if part.filename is not None:
                head += f'; filename="{part.filename}"'
            if part.media_type is not None:
                head += f"\r\nContent-Type: {part.media_type}"
            written.append(f"--{BOUNDARY}\r\n{head}\r\n\r\n{part.value}\r\n")
        return "".join([*written, f"--{BOUNDARY}--\r\n"]).encode()


SLICERS = [
    Slicer("orcaslicer", "OrcaSlicer/2.3.2", ORCA),
    Slicer("bambu-studio", "BambuStudio/2.2.0", ORCA),
    Slicer("prusaslicer", "PrusaSlicer/2.9.4", PRUSA),
    Slicer("superslicer", "SuperSlicer/2.7.61", ORCA),
    Slicer("cura", "Cura/5.11.0", CURA, "/api/settings"),
]


@pytest.fixture(params=SLICERS, ids=lambda slicer: slicer.name)
def slicer(request) -> Slicer:
    return request.param


@dataclass
class Workshop:
    api: httpx.AsyncClient
    headers: dict[str, str]
    model_id: int
    secret: str

    async def test(self, slicer: Slicer, address: str) -> httpx.Response:
        return await self.api.get(
            f"{address}{slicer.test_path}",
            headers={"X-Api-Key": self.secret, "User-Agent": slicer.user_agent},
        )

    async def upload(
        self, slicer: Slicer, address: str, *, prints: bool = False
    ) -> httpx.Response:
        return await self.api.post(
            f"{address}/api/files/local",
            headers={
                "X-Api-Key": self.secret,
                "User-Agent": slicer.user_agent,
                "Content-Type": f"multipart/form-data; boundary={BOUNDARY}",
            },
            content=slicer.body(prints=prints),
        )

    async def revisions(self) -> list[str]:
        model = await self.api.get(
            f"/api/v1/models/{self.model_id}", headers=self.headers
        )
        assert model.status_code == 200, model.text
        return [
            row["original_filename"]
            for row in model.json()["files"]
            if row["file_type"] == "gcode"
        ]

    async def queue(self) -> list[tuple[int, str]]:
        rows = await self.api.get("/api/v1/fleet/queue", headers=self.headers)
        assert rows.status_code == 200, rows.text
        return [(row["printer_id"], row["state"]) for row in rows.json()]


@pytest_asyncio.fixture
async def workshop(api, superuser_headers) -> Workshop:
    """A Vault holding bracket.stl and a key made the way Settings makes one."""
    source = await api.post(
        "/api/v1/ingest/model",
        headers=superuser_headers,
        files={"file": ("bracket.stl", tetrahedron().export(file_type="stl"), OCTET)},
    )
    assert source.status_code == 202, source.text
    settle()
    [model] = (await api.get("/api/v1/models", headers=superuser_headers)).json()
    key = await api.post(
        "/api/v1/auth/api-keys",
        headers=superuser_headers,
        json={"name": "Slicer", "access": "slicer_print"},
    )
    assert key.is_success, key.text
    return Workshop(api, superuser_headers, model["id"], key.json()["api_key"])


class TestSlicerUpload:
    async def test_the_upload_button_adds_a_revision_to_the_source_model(
        self, workshop, slicer
    ) -> None:
        tested = await workshop.test(slicer, "/slicer")
        sent = await workshop.upload(slicer, "/slicer")
        settle()

        assert (tested.status_code, sent.status_code) == (200, 201)
        assert await workshop.revisions() == ["bracket_PLA_12m.gcode"]
        assert await workshop.queue() == []

    async def test_upload_with_print_queues_the_revision_on_that_printer(
        self, workshop, slicer, e2e_db
    ) -> None:
        printer = build_printer(e2e_db)
        address = f"/slicer/printers/{printer.id}"

        tested = await workshop.test(slicer, address)
        sent = await workshop.upload(slicer, address, prints=True)
        settle()
        get_engine().advance(60)
        settle()

        assert (tested.status_code, sent.status_code) == (200, 201)
        assert await workshop.revisions() == ["bracket_PLA_12m.gcode"]
        assert await workshop.queue() == [(printer.id, "queued")]
