"""The real FTPS client against a loopback card with the quirks owners describe.

A lost confirmation must not lose or repeat an upload, a cut transfer must not
pass for a whole file, and a deletion whose answer is lost is asked only once.
"""

from __future__ import annotations

import pytest
from printstash_core.printers.bambu_storage import CardFolder

from app.modules.printing.printer_provider import ProviderError
from tests.fakes.bambu_card import FakeCard, Quirk
from tests.fakes.bambu_printer import emulated_printer

PROJECT = b"PK" + bytes(range(256)) * 2048


@pytest.fixture
def emulated(tmp_path, monkeypatch):
    with emulated_printer(monkeypatch, tmp_path) as printer:
        yield printer


@pytest.fixture
def card(emulated):
    return emulated.card


@pytest.fixture
def printer(emulated):
    return emulated.provider


@pytest.fixture
def project(tmp_path):
    path = tmp_path / "part.gcode.3mf"
    path.write_bytes(PROJECT)
    return path


class TestUpload:
    @pytest.mark.asyncio
    async def test_publishes_the_whole_file_under_its_own_name(
        self, card: FakeCard, printer, project
    ):
        await printer.upload(project, "part.gcode.3mf")

        assert card.files == {"cache/part.gcode.3mf": PROJECT}
        assert card.asked("STOR") != ["STOR cache/part.gcode.3mf"]

    @pytest.mark.parametrize(
        "quirk",
        [
            Quirk.SILENT_GOODBYE,
            Quirk.LATE_CONFIRMATION,
            Quirk.CONFIRMATION_LOST,
            Quirk.FALSE_FAILURE,
            Quirk.ONLY_RESUMED_SESSIONS,
        ],
    )
    @pytest.mark.asyncio
    async def test_sends_a_complete_file_once_whatever_the_printer_answers(
        self, card: FakeCard, printer, project, quirk
    ):
        card.quirks = {quirk}

        await printer.upload(project, "part.gcode.3mf")

        assert card.files == {"cache/part.gcode.3mf": PROJECT}
        assert len(card.asked("STOR")) == 1

    @pytest.mark.asyncio
    async def test_never_publishes_a_file_that_was_cut(
        self, card: FakeCard, printer, project, monkeypatch
    ):
        card.quirks = {Quirk.CUT_UPLOAD}
        monkeypatch.setattr("time.sleep", lambda _seconds: None)

        with pytest.raises(ProviderError):
            await printer.upload(project, "part.gcode.3mf")

        assert "cache/part.gcode.3mf" not in card.files

    @pytest.mark.asyncio
    async def test_hears_a_card_that_fills_up_while_the_file_is_sent(
        self, card: FakeCard, printer, project
    ):
        project.write_bytes(PROJECT * 32)
        card.quirks = {Quirk.FULL_HALFWAY}

        with pytest.raises(ProviderError) as refused:
            await printer.upload(project, "part.gcode.3mf")

        assert refused.value.action_code == "bambu_ftps_storage_full"
        assert (card.files, len(card.asked("STOR"))) == ({}, 1)


class TestListFolder:
    @pytest.mark.asyncio
    async def test_lists_only_the_videos_of_the_timelapse_folder(
        self, card: FakeCard, printer
    ):
        card.folders |= {"timelapse"}
        card.files = {
            "timelapse/video_1.mp4": b"12345",
            "timelapse/notes.txt": b"no",
            "cache/part.gcode.3mf": b"no",
        }

        listed = await printer.list_folder(CardFolder.TIMELAPSE)

        assert [(file.name, file.size) for file in listed] == [("video_1.mp4", 5)]

    @pytest.mark.asyncio
    async def test_shows_an_absent_folder_as_empty(self, printer):
        assert await printer.list_folder(CardFolder.MODELS) == []


class TestOpenFile:
    @pytest.mark.asyncio
    async def test_downloads_the_file_block_by_block(self, card: FakeCard, printer):
        card.files = {"timelapse/video_1.mp4": PROJECT}

        opened = await printer.open_file(CardFolder.TIMELAPSE, "video_1.mp4")

        assert opened.size == len(PROJECT)
        assert b"".join(opened.chunks) == PROJECT

    @pytest.mark.asyncio
    async def test_reports_a_download_that_was_cut(self, card: FakeCard, printer):
        card.files = {"timelapse/video_1.mp4": PROJECT}
        card.quirks = {Quirk.CUT_DOWNLOAD}
        opened = await printer.open_file(CardFolder.TIMELAPSE, "video_1.mp4")

        with pytest.raises(ProviderError) as failure:
            b"".join(opened.chunks)

        assert failure.value.action_code == "bambu_ftps_size_mismatch"

    @pytest.mark.parametrize(
        ("quirk", "code"),
        [
            pytest.param(Quirk.FALSE_FAILURE, "bambu_ftps_server_rejected", id="426"),
            pytest.param(Quirk.CONFIRMATION_LOST, "bambu_ftps_eof", id="lost-reply"),
        ],
    )
    @pytest.mark.asyncio
    async def test_withholds_the_last_block_until_confirmed(
        self, card: FakeCard, printer, quirk, code
    ):
        card.files = {"timelapse/video_1.mp4": PROJECT}
        card.quirks = {quirk}
        opened = await printer.open_file(CardFolder.TIMELAPSE, "video_1.mp4")
        received = []

        with pytest.raises(ProviderError) as failure:
            received.extend(opened.chunks)

        assert failure.value.action_code == code
        assert 0 < len(b"".join(received)) < len(PROJECT)
        assert card.asked("RETR") == ["RETR timelapse/video_1.mp4"]

    @pytest.mark.parametrize("name", ["../secret.mp4", "/etc/a.mp4", "a\\b.mp4"])
    @pytest.mark.asyncio
    async def test_refuses_a_name_that_leaves_the_folder(
        self, card: FakeCard, printer, name
    ):
        with pytest.raises(ProviderError) as failure:
            await printer.open_file(CardFolder.TIMELAPSE, name)

        assert failure.value.action_code == "bambu_ftps_path_invalid"
        assert card.commands == []


class TestDelete:
    @pytest.mark.asyncio
    async def test_removes_only_the_named_file(self, card: FakeCard, printer):
        card.files = {"timelapse/a.mp4": b"1", "timelapse/b.mp4": b"2"}
        card.folders |= {"timelapse"}

        deleted = await printer.delete_from_folder(
            CardFolder.TIMELAPSE, "a.mp4", matches=lambda _file: True
        )

        assert deleted is True
        assert card.files == {"timelapse/b.mp4": b"2"}

    @pytest.mark.asyncio
    async def test_asks_once_when_the_answer_is_lost(self, card: FakeCard, printer):
        card.files = {"timelapse/a.mp4": b"1"}
        card.folders |= {"timelapse"}
        card.quirks = {Quirk.DELETION_ANSWER_LOST}

        with pytest.raises(ProviderError) as failure:
            await printer.delete_from_folder(
                CardFolder.TIMELAPSE, "a.mp4", matches=lambda _file: True
            )

        assert failure.value.code == "bambu_file_deletion_unknown"
        assert card.asked("DELE") == ["DELE timelapse/a.mp4"]
