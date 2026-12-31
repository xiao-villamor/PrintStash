"""The emulated camera shows what its printer received, as far as it has printed it.

A test of the finish photo or of failure alerts trusts these pictures. One that ignores
the file, the progress or the fault would let that test pass over a broken feature.
"""

from __future__ import annotations

import io

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from printstash_core_testkit.gcode_path import read_toolpath
from printstash_core_testkit.mock_camera import DEMO, add_camera
from printstash_core_testkit.mock_printer import create_app

ORANGE = "#ff7a00"
TOWER = "tower.gcode"
SIZE = (320, 180)
SQUARE = b"""; printable_area = 0x0,120x0,120x100,0x100
M83
G1 X40 Y40 Z0.2 F6000
G1 X80 E2
G1 Y60 E1
G1 X40 E2
G1 Y40 E1
"""


def _tower() -> bytes:
    """A square column, tall enough to see and quick to draw."""
    lines = ["; printable_area = 0x0,120x0,120x120,0x120", "M83", "G1 X35 Y35 F6000"]
    for layer in range(1, 81):
        lines.append(f"G0 Z{layer * 0.8:.1f}")
        for corner in ("X85 Y35", "X85 Y85", "X35 Y85", "X35 Y35"):
            lines.append(f"G1 {corner} E2")
    return "\n".join(lines).encode()


def _printer(**options) -> TestClient:
    app, state = create_app(total_seconds=600, print_seconds=600, **options)
    add_camera(app, state, size=SIZE)
    state.store(TOWER, _tower())
    return TestClient(app)


@pytest.fixture
def printer() -> TestClient:
    return _printer()


def _control(printer: TestClient, **change) -> dict:
    response = printer.post("/control", json={"playing": False, **change})
    assert response.status_code == 200, response.text
    return response.json()


def _pixels(printer: TestClient) -> np.ndarray:
    response = printer.get("/snapshot.jpg")
    assert response.headers["content-type"] == "image/jpeg"
    return np.asarray(Image.open(io.BytesIO(response.content)), float)


def _filament(printer: TestClient) -> int:
    """How many pixels have the colour of the filament."""
    red, green, blue = np.moveaxis(_pixels(printer), 2, 0)
    return int(((red > green * 1.5) & (green > blue * 1.6) & (red > 60)).sum())


class TestToolpath:
    def test_keeps_only_the_extruding_moves(self) -> None:
        path = read_toolpath(SQUARE)

        assert path.end.tolist() == [
            [80, 40, 0.2],
            [80, 60, 0.2],
            [40, 60, 0.2],
            [40, 40, 0.2],
        ]
        assert path.bed == (120, 100)

    @pytest.mark.parametrize(
        "lines",
        [
            "G90\nM82\nG1 X10 E1\nG1 X20 E2\nG1 X30 E1.5\nG92 E0\nG1 X40 E1",
            "G90\nM83\nG1 X10 E1\nG1 X20 E1\nG1 X30 E-0.5\nG1 X40 E1",
            "G91\nG1 X10 E1\nG1 X10 E1\nG1 X10 E-0.5\nG1 X10 E1",
        ],
        ids=["absolute", "relative-extruder", "relative"],
    )
    def test_reads_each_way_to_give_distances(self, lines: str) -> None:
        assert read_toolpath(lines.encode()).end[:, 0].tolist() == [10, 20, 40]

    @pytest.mark.parametrize(("code", "side"), [("G2", 1), ("G3", -1)])
    def test_bends_arcs_to_their_own_side(self, code: str, side: int) -> None:
        path = read_toolpath(f"M83\nG1 X10 Y50\n{code} X30 Y50 I10 J0 E1".encode())

        middle = path.end[len(path.end) // 2 - 1]
        assert middle[:2] == pytest.approx([20, 50 + 10 * side], abs=1.5)
        assert path.end[-1][:2] == pytest.approx([30, 50])

    def test_draws_a_full_circle_when_an_arc_ends_where_it_starts(self) -> None:
        path = read_toolpath(b"M83\nG1 X10 Y50\nG2 X10 Y50 I10 J0 E1")

        assert path.end[:, 0].max() == pytest.approx(30, abs=0.5)

    @pytest.mark.parametrize("data", [b"", b"G28\nM104 S0\n", b"\x00\xff\x47"])
    def test_a_file_without_extrusion_is_empty(self, data: bytes) -> None:
        assert len(read_toolpath(data).clock) == 0

    def test_time_passes_for_travel_too(self) -> None:
        path = read_toolpath(SQUARE)

        assert [path.laid(done) for done in (0.3, 0.7, 1)] == [0, 2, 4]


class TestPicture:
    def test_an_idle_printer_shows_an_empty_bed(self, printer: TestClient) -> None:
        assert printer.get("/state").json()["file"] == ""
        assert _filament(printer) == 0

    def test_draws_the_file_that_moonraker_received(self, printer: TestClient) -> None:
        printer.post("/server/files/upload", files={"file": ("part.gcode", _tower())})
        printer.post("/printer/print/start?filename=part.gcode")

        _control(printer, color=ORANGE, progress=0.1)
        early = _filament(printer)
        state = _control(printer, progress=0.9)

        assert state["file"] == "part.gcode"
        assert 0 < early < _filament(printer) / 2

    def test_keeps_the_part_until_the_bed_is_cleared(self, printer: TestClient) -> None:
        _control(printer, start=TOWER, progress=0.6, color=ORANGE)
        printer.post("/printer/print/cancel")
        assert _filament(printer) > 100

        printer.post("/printer/gcode/script?script=SDCARD_RESET_FILE")
        assert _filament(printer) == 0

    def test_a_replaced_file_does_not_change_the_part_on_the_bed(
        self, printer: TestClient
    ) -> None:
        _control(printer, start=TOWER)
        before = printer.get("/state").json()["segments"]
        printer.post("/server/files/upload", files={"file": (TOWER, SQUARE)})

        assert printer.get("/state").json()["segments"] == before

    def test_turning_the_camera_changes_the_view(self, printer: TestClient) -> None:
        _control(printer, start=TOWER, progress=0.5)
        corner = _pixels(printer)
        _control(printer, azimuth=-90, elevation=78, zoom=2)

        assert np.abs(_pixels(printer) - corner).mean() > 10

    @pytest.mark.parametrize("azimuth", [-150, -90, -30, 30, 90, 150])
    @pytest.mark.parametrize("zoom", [0.4, 4])
    def test_draws_the_machine_from_every_side(
        self, printer: TestClient, azimuth: float, zoom: float
    ) -> None:
        state = _control(printer, start=TOWER, progress=0.2, azimuth=azimuth, zoom=zoom)

        assert state["azimuth"] == azimuth
        assert _pixels(printer).shape == (180, 320, 3)


class TestLoading:
    def test_prints_an_uploaded_file(self, printer: TestClient) -> None:
        loaded = printer.put("/gcode?name=square.gcode", content=SQUARE).json()
        assert (loaded["printer"], "square.gcode" in loaded["files"]) == (
            "standby",
            True,
        )

        started = printer.put(
            "/gcode?name=square.gcode&start=true", content=SQUARE
        ).json()
        assert (started["printer"], started["segments"]) == ("printing", 4)
        assert printer.get("/server/files/gcodes/square.gcode").content == SQUARE

    def test_has_a_file_to_try_the_camera_with(self, printer: TestClient) -> None:
        assert _control(printer, start=DEMO)["segments"] > 10_000

    def test_refuses_a_file_that_prints_nothing(self, printer: TestClient) -> None:
        assert (
            printer.put("/gcode?name=empty.gcode", content=b"G28\n").status_code == 422
        )
        assert "empty.gcode" not in printer.get("/state").json()["files"]

    def test_refuses_to_start_a_file_it_does_not_have(
        self, printer: TestClient
    ) -> None:
        assert printer.post("/control", json={"start": "gone.gcode"}).status_code == 404

    def test_replacing_a_print_leaves_it_cancelled(self) -> None:
        printer = _printer(controls=True)
        _control(printer, start=TOWER)
        printer.put("/gcode?name=square.gcode&start=true", content=SQUARE)

        jobs = printer.get("/server/history/list").json()["result"]["jobs"]
        assert [(job["filename"], job["status"]) for job in jobs] == [
            ("square.gcode", "in_progress"),
            (TOWER, "cancelled"),
        ]


class TestControl:
    def test_finishing_records_the_print(self, printer: TestClient) -> None:
        _control(printer, start=TOWER)
        state = _control(printer, playing=True, progress=1)

        assert state["printer"] == "complete"
        jobs = printer.get("/server/history/list").json()["result"]["jobs"]
        assert [job["status"] for job in jobs] == ["completed"]

    def test_a_new_pace_keeps_the_progress(self, printer: TestClient) -> None:
        _control(printer, start=TOWER, progress=0.5)
        state = _control(printer, duration=60)

        assert (state["progress"], state["duration"]) == pytest.approx((0.5, 60))

    @pytest.mark.parametrize(
        ("change", "status"),
        [
            ({"progress": 0.5}, 409),
            ({"progress": 2}, 422),
            ({"fault": "fire"}, 422),
            ({"color": "red"}, 422),
            ({"elevation": 90}, 422),
            ({"unknown": 1}, 422),
        ],
    )
    def test_refuses_what_it_cannot_do(
        self, printer: TestClient, change: dict, status: int
    ) -> None:
        assert printer.post("/control", json=change).status_code == status


class TestFaults:
    @pytest.mark.parametrize("fault", ["spaghetti", "detached"])
    def test_a_failed_print_looks_different(
        self, printer: TestClient, fault: str
    ) -> None:
        _control(printer, start=TOWER, progress=0.7)
        sound = _pixels(printer)
        _control(printer, fault=fault, fault_at=0.3)

        assert np.abs(_pixels(printer) - sound).mean() > 1

    def test_a_failure_begins_at_the_present_unless_told(
        self, printer: TestClient
    ) -> None:
        state = _control(printer, start=TOWER, progress=0.4, fault="spaghetti")

        assert state["fault_at"] == pytest.approx(0.4)

    def test_a_dark_room_is_almost_black(self, printer: TestClient) -> None:
        _control(printer, fault="dark")

        assert _pixels(printer).mean() < 12

    def test_an_offline_camera_leaves_the_printer_working(
        self, printer: TestClient
    ) -> None:
        _control(printer, fault="offline")

        assert printer.get("/snapshot.jpg").status_code == 503
        assert printer.get("/stream.mjpeg").status_code == 503
        assert printer.get("/printer/info").status_code == 200

    def test_garbage_is_not_a_picture(self, printer: TestClient) -> None:
        _control(printer, fault="garbage")

        assert not printer.get("/snapshot.jpg").content.startswith(b"\xff\xd8")

    def test_a_new_print_starts_without_the_last_fault(
        self, printer: TestClient
    ) -> None:
        _control(printer, start=TOWER, fault="spaghetti")

        assert _control(printer, start=TOWER)["fault"] == "none"


class TestMoonraker:
    def test_advertises_the_camera(self, printer: TestClient) -> None:
        (webcam,) = printer.get("/server/webcams/list").json()["result"]["webcams"]

        assert printer.get(f"/{webcam['snapshot_url']}").status_code == 200

    def test_a_printer_without_a_camera_advertises_none(self) -> None:
        printer = TestClient(create_app()[0])

        assert printer.get("/server/webcams/list").json() == {"result": {"webcams": []}}

    def test_the_api_key_guards_moonraker_but_not_the_camera(self) -> None:
        printer = _printer(api_key="secret")

        assert printer.get("/server/webcams/list").status_code == 401
        assert printer.get("/snapshot.jpg").status_code == 200
        assert printer.put("/gcode?name=a.gcode", content=SQUARE).status_code == 200

    def test_the_page_controls_the_same_printer(self, printer: TestClient) -> None:
        page = printer.get("/")

        assert page.headers["content-type"].startswith("text/html")
        assert "stream.mjpeg" in page.text
