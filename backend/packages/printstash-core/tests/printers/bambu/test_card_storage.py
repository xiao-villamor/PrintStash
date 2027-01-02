"""Files on a Bambu memory card: four places, one delete, no guessed uploads.

A person can list, download and delete files in a closed set of folders. The
name of a file comes back from a browser, so it must never reach another folder.
A delete needs a printer that is known to be idle, matches the file in a new
listing and is asked once.

An upload is different: sending bytes again harms nothing but time. Some
firmware confirms a complete file late, never, or with an error, so its size on
a new connection decides whether it has to be sent again.
"""

import json
import ssl
from ftplib import error_perm, error_temp

import pytest

from printstash_core.printers import bambu_storage
from printstash_core.printers.bambu_storage import CardFile, CardFolder
from printstash_core.printers.models import ProviderError

from .conftest import FakeFtpsClient, ScriptedMqttClient, make_client

IDLE = {"gcode_state": "IDLE"}
VIDEO = "video_2026-01-02.mp4"
CONTENT = b"G28\n"


class Card(FakeFtpsClient):
    """A card that lists its folders, sends files and deletes them."""

    def __init__(self, listings=None, *, delete_failure=None):
        super().__init__()
        self.listings = listings or {}
        self.delete_failure = delete_failure

    def retrlines(self, command, collect):
        self.calls.append(("retrlines", command))
        if command not in self.listings:
            raise error_perm("550 no such folder")
        for line in self.listings[command]:
            collect(line)

    def delete(self, path):
        self.calls.append(("delete", path))
        if self.delete_failure is not None:
            raise self.delete_failure

    def voidcmd(self, command):
        self.calls.append(("voidcmd", command))

    def voidresp(self):
        self.calls.append(("voidresp",))
        return "226 done"

    def transfercmd(self, command):
        self.calls.append(("transfercmd", command))
        return _Blocks(self.download)

    @property
    def deleted(self):
        return [call[1] for call in self.calls if call[0] == "delete"]


class _Blocks:
    def __init__(self, content):
        self.content = content
        self.closed = False

    def recv(self, _size):
        block, self.content = self.content[:3], self.content[3:]
        return block

    def close(self):
        self.closed = True


class StatusSession(ScriptedMqttClient):
    """Answers a full status request with one report, or stays silent."""

    def __init__(self, report):
        super().__init__()
        self.report = report

    def publish(self, topic, payload, *, qos, retain):
        info = super().publish(topic, payload, qos=qos, retain=retain)
        if self.report is not None and "pushing" in json.loads(payload):
            self._deliver(
                {"print": {"command": "push_status", "msg": 0, **self.report}}
            )
        return info


def _file(name, size=120):
    return f"-rw-r--r-- 1 bblp ftp {size} Nov 10 10:00 {name}"


def _folder(name):
    return f"drwxr-xr-x 1 bblp ftp 0 Nov 10 10:00 {name}"


def _client(card, report=None):
    return make_client(
        ftps_client_factory=lambda: card,
        mqtt_client_factory=lambda: StatusSession(report),
        answer_timeout=0.02,
    )


def _anything(_file):
    return True


class TestListFolder:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("folder", "command", "kept"),
        [
            (CardFolder.ROOT, "LIST", "cube.3mf"),
            (CardFolder.MODELS, "LIST model", "cube.gcode"),
            (CardFolder.TIMELAPSE, "LIST timelapse", VIDEO),
        ],
    )
    async def test_reads_one_folder(self, folder, command, kept):
        card = Card({command: ["total 3", _file(kept), _folder("other")]})
        listed = await _client(card).list_folder(folder)
        assert listed == [CardFile(kept, 120, "Nov 10 10:00")]
        assert [call for call in card.calls if call[0] == "retrlines"] == [
            ("retrlines", command)
        ]

    @pytest.mark.asyncio
    async def test_leaves_out_what_a_folder_is_not_for(self):
        card = Card({"LIST": [_file(VIDEO), _file("verify_job"), _file(".hidden.3mf")]})
        assert await _client(card).list_folder(CardFolder.ROOT) == []

    @pytest.mark.asyncio
    async def test_reads_a_missing_folder_as_empty(self):
        assert await _client(Card()).list_folder(CardFolder.TIMELAPSE) == []

    @pytest.mark.asyncio
    async def test_reports_a_card_that_cannot_be_read(self):
        with pytest.raises(ProviderError) as refused:
            await _client(Card()).list_folder(CardFolder.ROOT)
        assert refused.value.action_code == "bambu_ftps_not_found"


class TestListingLimits:
    """A scan that stops half way would mark every file after it as missing."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("limit", "listings"),
        [
            pytest.param(
                "_MOST_ENTRIES",
                {"LIST cache": [_file("a.3mf"), _file("b.3mf"), _file("c.3mf")]},
                id="files-in-one-folder",
            ),
            pytest.param(
                "_MOST_ENTRIES",
                {
                    "LIST cache": [_folder("Parts"), _file("a.3mf")],
                    "LIST cache/Parts": [_file("b.3mf")],
                },
                id="files-in-all-folders",
            ),
            pytest.param(
                "_MOST_FOLDERS",
                {"LIST cache": [_folder("Parts"), _folder("Toys")]},
                id="folders",
            ),
        ],
    )
    async def test_fails_whole_past_a_limit(self, monkeypatch, limit, listings):
        monkeypatch.setattr(bambu_storage, limit, 2)
        with pytest.raises(ProviderError, match="bambu_inventory_too_large"):
            await _client(Card(listings)).list_files()


class TestDeleteFromFolder:
    @pytest.mark.asyncio
    async def test_deletes_the_listed_file(self):
        card = Card({"LIST timelapse": [_file(VIDEO)]})
        deleted = await _client(card, IDLE).delete_from_folder(
            CardFolder.TIMELAPSE, VIDEO, matches=lambda file: file.size == 120
        )
        assert deleted is True
        assert card.deleted == [f"timelapse/{VIDEO}"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "listing",
        [
            pytest.param([], id="gone"),
            pytest.param([_file(VIDEO, 121)], id="replaced"),
            pytest.param([_file("other.mp4")], id="only-another-file"),
        ],
    )
    async def test_deletes_nothing_when_the_file_changed(self, listing):
        card = Card({"LIST timelapse": listing})
        deleted = await _client(card, IDLE).delete_from_folder(
            CardFolder.TIMELAPSE, VIDEO, matches=lambda file: file.size == 120
        )
        assert (deleted, card.deleted) == (False, [])

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "name",
        ["../cache/cube.3mf", "/cache/cube.3mf", "..", ".hidden.mp4", "a\\b.mp4"]
        + ["thumbnail/a.mp4", "a\r\nDELE b.mp4", "cube.3mf", ""],
    )
    async def test_refuses_a_name_that_leaves_the_folder(self, name):
        card = Card({"LIST timelapse": [_file(VIDEO)]})
        with pytest.raises(ProviderError) as refused:
            await _client(card, IDLE).delete_from_folder(
                CardFolder.TIMELAPSE, name, matches=_anything
            )
        assert refused.value.action_code == "bambu_ftps_path_invalid"
        assert card.calls == []


class TestDeleteFile:
    @pytest.mark.asyncio
    async def test_deletes_a_file_in_the_cache(self):
        card = Card()
        assert await _client(card, IDLE).delete_file("Parts/cube.3mf") == {"ok": True}
        assert card.deleted == ["cache/Parts/cube.3mf"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("report", "code"),
        [
            pytest.param(None, "bambu_state_unknown", id="silent"),
            pytest.param({"gcode_state": ""}, "bambu_state_unknown", id="no-state"),
            pytest.param({"gcode_state": "RUNNING"}, "bambu_printing", id="printing"),
            pytest.param({"gcode_state": "PAUSE"}, "bambu_printing", id="paused"),
            pytest.param(
                {**IDLE, "fun": "20000000"}, "bambu_developer_mode_off", id="read-only"
            ),
        ],
    )
    async def test_deletes_nothing_unless_the_printer_is_free(self, report, code):
        card = Card()
        with pytest.raises(ProviderError) as refused:
            await _client(card, report).delete_file("cube.3mf")
        assert (refused.value.code, card.deleted) == (code, [])

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "loss", [TimeoutError(), EOFError(), ConnectionResetError()], ids=repr
    )
    async def test_asks_once_when_the_answer_is_lost(self, loss):
        card = Card(delete_failure=loss)
        with pytest.raises(ProviderError) as unknown:
            await _client(card, IDLE).delete_file("cube.3mf")
        assert unknown.value.code == "bambu_file_deletion_unknown"
        assert card.deleted == ["cache/cube.3mf"]

    @pytest.mark.asyncio
    async def test_reports_a_file_the_printer_does_not_have(self):
        card = Card(delete_failure=error_perm("550 no such file"))
        with pytest.raises(ProviderError) as refused:
            await _client(card, IDLE).delete_file("cube.3mf")
        assert refused.value.action_code == "bambu_ftps_not_found"

    @pytest.mark.asyncio
    async def test_refuses_a_name_that_leaves_the_cache(self):
        card = Card()
        with pytest.raises(ProviderError):
            await _client(card, IDLE).delete_file("../timelapse/a.mp4")
        assert card.calls == []


class TestOpenFile:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("folder", "name", "path"),
        [
            (None, "Parts/cube.3mf", "cache/Parts/cube.3mf"),
            (CardFolder.ROOT, "cube.3mf", "cube.3mf"),
            (CardFolder.TIMELAPSE, VIDEO, f"timelapse/{VIDEO}"),
        ],
    )
    async def test_reads_a_file_in_blocks(self, folder, name, path):
        card = Card()
        card.download = CONTENT
        opened = await _client(card).open_file(folder, name)
        assert (opened.size, b"".join(opened.chunks)) == (4, CONTENT)
        assert ("transfercmd", f"RETR {path}") in card.calls
        assert card.calls[-1] == ("close",)

    @pytest.mark.asyncio
    async def test_fails_when_the_file_ends_early(self):
        card = Card()
        card.download, card.remote_size = CONTENT, 9
        opened = await _client(card).open_file(CardFolder.ROOT, "cube.3mf")
        with pytest.raises(ProviderError, match="bambu_download_size_mismatch"):
            list(opened.chunks)

    @pytest.mark.parametrize("size", [0, 3], ids=["empty", "one-block"])
    @pytest.mark.asyncio
    async def test_withholds_the_advertised_length_when_the_file_grows(self, size):
        card = Card()
        card.download, card.remote_size = CONTENT, size
        opened = await _client(card).open_file(CardFolder.ROOT, "cube.3mf")
        received = []

        with pytest.raises(ProviderError, match="bambu_download_size_mismatch"):
            received.extend(opened.chunks)

        assert received == []
        assert card.calls[-1] == ("close",)

    @pytest.mark.asyncio
    async def test_closes_the_connection_when_the_reader_leaves(self):
        card = Card()
        card.download = CONTENT
        opened = await _client(card).open_file(CardFolder.ROOT, "cube.3mf")
        next(opened.chunks)
        opened.close()
        assert ("voidresp",) not in card.calls
        assert card.calls[-1] == ("close",)

    @pytest.mark.asyncio
    async def test_refuses_a_name_that_leaves_the_folder(self):
        card = Card()
        with pytest.raises(ProviderError):
            await _client(card).open_file(CardFolder.ROOT, "logger/a.3mf")
        assert card.calls == []


class SlowCard(FakeFtpsClient):
    """Fails its first ``step`` after keeping ``kept`` bytes of the upload."""

    def __init__(self, step, failure, *, kept=None):
        super().__init__()
        self.step, self.failure, self.kept = step, failure, kept
        self.files = {}

    def _fail_once(self, step):
        if self.step == step:
            self.step = None
            raise self.failure

    def storbinary(self, command, source):
        self.calls.append(("storbinary", command))
        sent = source.read()
        path = command.removeprefix("STOR ")
        self.files[path] = sent[: self.kept] if self.step else sent
        self._fail_once("store")

    def size(self, path):
        self.calls.append(("size", path))
        self._fail_once("size")
        if path not in self.files:
            raise error_perm("550 no such file")
        return len(self.files[path])

    def rename(self, source, destination):
        self.calls.append(("rename", source, destination))
        self._fail_once("rename")
        self.files[destination] = self.files.pop(source)
        self._fail_once("rename-answer")

    def delete(self, path):
        self.calls.append(("delete", path))
        if self.files.pop(path, None) is None:
            raise error_perm("550 no such file")

    @property
    def uploads(self):
        return len([call for call in self.calls if call[0] == "storbinary"])


UNCONFIRMED = pytest.mark.parametrize(
    "failure",
    [
        pytest.param(TimeoutError(), id="confirmation-too-late"),
        pytest.param(EOFError(), id="connection-closed"),
        pytest.param(ssl.SSLError("bad goodbye"), id="tls-goodbye"),
        pytest.param(error_temp("426 connection closed"), id="426"),
    ],
)


class TestUnconfirmedUpload:
    @pytest.mark.asyncio
    @UNCONFIRMED
    async def test_publishes_a_complete_file_without_sending_it_again(
        self, failure, source_file
    ):
        card = SlowCard("store", failure)
        await _client(card).upload(source_file, "cube.gcode")
        assert card.files == {"cache/cube.gcode": CONTENT}
        assert card.uploads == 1

    @pytest.mark.asyncio
    async def test_sends_an_incomplete_file_again(self, source_file):
        card = SlowCard("store", TimeoutError(), kept=2)
        await _client(card).upload(source_file, "cube.gcode")
        assert card.files["cache/cube.gcode"] == CONTENT
        assert card.uploads == 2

    @pytest.mark.asyncio
    async def test_reports_an_incomplete_file_the_printer_refused(self, source_file):
        card = SlowCard("store", error_temp("426 connection closed"), kept=2)
        with pytest.raises(ProviderError) as refused:
            await _client(card).upload(source_file, "cube.gcode")
        assert refused.value.action_code == "bambu_ftps_server_rejected"
        assert card.files == {}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("step", ["rename", "rename-answer"])
    async def test_finishes_an_interrupted_rename(self, step, source_file):
        card = SlowCard(step, TimeoutError())
        await _client(card).upload(source_file, "cube.gcode")
        assert card.files == {"cache/cube.gcode": CONTENT}
        assert card.uploads == 1

    @pytest.mark.asyncio
    async def test_never_takes_an_older_file_for_the_upload(self, source_file):
        card = SlowCard("store", error_temp("426 connection closed"), kept=0)
        card.files["cache/cube.gcode"] = b"old\n"
        with pytest.raises(ProviderError):
            await _client(card).upload(source_file, "cube.gcode")
        assert card.files["cache/cube.gcode"] == b"old\n"

    @pytest.mark.asyncio
    async def test_reports_the_transfer_failure_when_the_check_cannot_connect(
        self, source_file
    ):
        class Lost(SlowCard):
            def connect(self, host, port):
                super().connect(host, port)
                if self.uploads:
                    raise ConnectionRefusedError

        card = Lost("store", error_temp("426 connection closed"))
        with pytest.raises(ProviderError) as refused:
            await _client(card).upload(source_file, "cube.gcode")
        assert refused.value.action_code == "bambu_ftps_server_rejected"


class TestRefusedUpload:
    """A printer that says no keeps no part of the file and says why."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("reply", "code"),
        [
            pytest.param(
                error_temp("452 no space"), "bambu_ftps_storage_full", id="452"
            ),
            pytest.param(
                error_perm("552 no space"), "bambu_ftps_storage_full", id="552"
            ),
            pytest.param(
                error_perm("550 cannot open"),
                "bambu_ftps_storage_unavailable",
                id="no-folder",
            ),
            pytest.param(
                error_perm("553 cannot create"),
                "bambu_ftps_storage_unavailable",
                id="no-usb-drive",
            ),
            pytest.param(
                error_temp("451 local error"), "bambu_ftps_server_rejected", id="451"
            ),
            pytest.param(
                error_perm("530 log in first"),
                "bambu_ftps_authentication_failed",
                id="access-code",
            ),
        ],
    )
    async def test_names_the_reason_once_the_part_is_gone(
        self, reply, code, source_file
    ):
        card = SlowCard("store", reply, kept=2)
        with pytest.raises(ProviderError) as refused:
            await _client(card).upload(source_file, "cube.gcode")
        assert refused.value.action_code == code
        assert (card.files, card.uploads) == ({}, 1)

    @pytest.mark.asyncio
    async def test_keeps_the_file_sent_before(self, source_file):
        card = SlowCard("store", error_temp("452 no space"), kept=2)
        card.files["cache/cube.gcode"] = CONTENT
        with pytest.raises(ProviderError):
            await _client(card).upload(source_file, "cube.gcode")
        assert card.files == {"cache/cube.gcode": CONTENT}

    @pytest.mark.asyncio
    async def test_reports_the_refusal_when_the_part_stays(self, source_file):
        class Stubborn(SlowCard):
            def delete(self, path):
                raise EOFError

        card = Stubborn("store", error_temp("452 no space"), kept=2)
        with pytest.raises(ProviderError) as refused:
            await _client(card).upload(source_file, "cube.gcode")
        assert refused.value.action_code == "bambu_ftps_storage_full"
        assert "cache/cube.gcode" not in card.files

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("step", "reply", "code"),
        [
            pytest.param(
                "size",
                error_perm("550 no such file"),
                "bambu_ftps_not_found",
                id="size-unknown",
            ),
            pytest.param(
                "rename",
                error_perm("553 name not allowed"),
                "bambu_ftps_path_invalid",
                id="name-refused",
            ),
        ],
    )
    async def test_blames_no_drive_for_a_file_it_took(
        self, step, reply, code, source_file
    ):
        card = SlowCard(step, reply)
        with pytest.raises(ProviderError) as refused:
            await _client(card).upload(source_file, "cube.gcode")
        assert refused.value.action_code == code
        assert card.files == {}

    @pytest.mark.asyncio
    async def test_leaves_no_part_when_the_name_is_refused_on_a_new_connection(
        self, source_file
    ):
        class Refusing(SlowCard):
            def rename(self, source, destination):
                raise error_perm("553 name not allowed")

        card = Refusing("store", TimeoutError())
        with pytest.raises(ProviderError) as refused:
            await _client(card).upload(source_file, "cube.gcode")
        assert refused.value.action_code == "bambu_ftps_path_invalid"
        assert card.files == {}
