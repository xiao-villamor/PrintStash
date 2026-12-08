"""Native plugin failures must never cancel Orca's G-code export.

The external Orca binding is represented by the documented 2.5 contract.
Failures are injected only at the HTTP boundary; parsing and multipart are real.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from urllib.error import HTTPError, URLError

import pytest

from tests.fakes.orca_host import Step, export_context, plugin_host


@pytest.fixture
def host():
    with plugin_host() as loaded:
        yield loaded


@pytest.fixture
def configured(host):
    capability = host.capabilities[0]()
    capability.save_config(
        json.dumps(
            {
                "enabled": True,
                "url": "https://printstash.example.test",
                "username": "test-user",
                "api_key": "psk_fake_test_key",
            }
        )
    )
    return capability


@pytest.fixture
def exported(tmp_path):
    path = tmp_path / "export.gcode.pp"
    path.write_text("; printing object bracket.stl id:0 copy 0\nG28\n")
    return export_context(path)


class TestPrintStashPlugin:
    def test_registers_one_native_capability(self, host):
        assert [cap().get_name() for cap in host.capabilities] == [
            "Upload to PrintStash"
        ]


class TestParseConfig:
    def test_normalizes_saved_settings(self, host):
        config = host.module.parse_config(
            json.dumps(
                {
                    "enabled": True,
                    "url": "https://example.test/stash/",
                    "username": " user ",
                    "api_key": "psk_fake_key",
                    "collection": "Parts/Useful",
                    "revision_notes": "Works well",
                    "revision_status": "known_good",
                    "recommended": True,
                }
            )
        )

        assert config == {
            "enabled": True,
            "url": "https://example.test/stash",
            "username": "user",
            "api_key": "psk_fake_key",
            "collection": "Parts/Useful",
            "strict_mapping": False,
            "revision_label": None,
            "revision_notes": "Works well",
            "revision_status": "known_good",
            "recommended": True,
        }

    @pytest.mark.parametrize(
        "raw",
        [
            pytest.param("null", id="null"),
            pytest.param("[]", id="array"),
            pytest.param("broken", id="malformed-json"),
            pytest.param('{"enabled":"false"}', id="boolean-string"),
            pytest.param('{"api_key":7}', id="wrong-text-type"),
            pytest.param('{"revision_status":"invalid"}', id="unknown-status"),
            pytest.param('{"enabled":true}', id="missing-credentials"),
            pytest.param('{"unexpected":true}', id="unknown-setting"),
        ],
    )
    def test_rejects_malformed_settings(self, host, raw):
        with pytest.raises((ValueError, TypeError)):
            host.module.parse_config(raw)

    @pytest.mark.parametrize(
        "url",
        [
            "file:///tmp/stash",
            "https://user:secret@example.test",
            "https://example.test?api_key=secret",
            "https://example.test/#secret",
            "https://",
            "http://example.test:99999",
            "http://example.test:invalid",
        ],
        ids=[
            "scheme",
            "userinfo",
            "query",
            "fragment",
            "missing-host",
            "port-range",
            "port-text",
        ],
    )
    def test_rejects_invalid_server_urls(self, host, url):
        with pytest.raises((ValueError, TypeError)):
            host.module.parse_config(
                json.dumps(
                    {
                        "enabled": True,
                        "url": url,
                        "username": "user",
                        "api_key": "psk_fake",
                    }
                )
            )


class TestPrintStashUpload:
    def test_starts_disabled(self, host, exported):
        result = host.capabilities[0]().execute(exported)

        assert result.status == "skipped"
        assert "disabled" in result.message

    def test_ignores_geometry_steps(self, configured):
        result = configured.execute(SimpleNamespace(step=Step.posSlice))

        assert result.status == "skipped"

    def test_keeps_defaults_independent(self, host):
        first = host.capabilities[0]().get_default_config()
        first["enabled"] = True

        assert host.capabilities[0]().get_default_config()["enabled"] is False

    def test_contains_invalid_configuration(self, configured, exported, capsys):
        configured.config = '{"url":"secret-invalid-config"'

        result = configured.execute(exported)

        assert result.status == "skipped"
        assert "secret-invalid-config" not in result.message + capsys.readouterr().err

    @pytest.mark.parametrize(
        "error",
        [
            URLError("secret-network-error"),
            PermissionError("secret-permission-error"),
            TimeoutError("secret-timeout"),
        ],
        ids=["network", "permission", "timeout"],
    )
    def test_keeps_export_on_login_failure(
        self, host, configured, exported, monkeypatch, error
    ):
        def failed_request(*args, **kwargs):
            raise error

        monkeypatch.setattr(host.upload.urlrequest, "urlopen", failed_request)

        result = configured.execute(exported)

        assert result.status == "skipped"
        assert "G-code export continues" in result.message
        assert "secret" not in result.message

    def test_keeps_export_on_upload_rejection(
        self, host, configured, exported, monkeypatch
    ):
        class LoginResponse:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def read(self):
                return b'{"access_token":"fake-token"}'

        def response(req, **kwargs):
            if req.full_url.endswith("/auth/login"):
                return LoginResponse()
            raise HTTPError(req.full_url, 403, "Forbidden", {}, None)

        monkeypatch.setattr(host.upload.urlrequest, "urlopen", response)

        result = configured.execute(exported)

        assert result.status == "skipped"
        assert "Upload failed" in result.message

    def test_contains_missing_export_file(self, configured, tmp_path):
        result = configured.execute(export_context(tmp_path / "missing.gcode"))

        assert result.status == "skipped"
        assert "FileNotFoundError" in result.message


@pytest.mark.parametrize("dirty", [True, False], ids=["edited", "unchanged"])
def test_project_save_events_publish_only_edited_projects(
    configured, host, tmp_path, dirty
):
    from enum import Enum

    from printstash_orca_project_sync import ProjectQueue, ProjectSource

    event = Enum(
        "LifecycleEvent",
        "PluginOpenRequested ProjectBeforeSave ProjectAfterSave ProjectClosed NewProject",
    )
    host.bindings.LifecycleEvent = event
    original = tmp_path / "opened.3mf"
    edited = tmp_path / "my-print.3mf"
    original.write_bytes(b"original")
    host.bindings.host = SimpleNamespace(
        plater=lambda: SimpleNamespace(
            project_path=lambda: str(original), is_project_dirty=lambda: dirty
        )
    )
    queue = ProjectQueue(tmp_path / "queue")
    source = ProjectSource("https://printstash.example.test", "test-user", 7)
    queue.bind(original, source)
    configured._project_queue = queue
    configured._schedule_project_upload = lambda config: None

    configured.on_lifecycle_event(
        event.ProjectBeforeSave, SimpleNamespace(name=str(edited))
    )
    edited.write_bytes(b"saved with supports")
    configured.on_lifecycle_event(
        event.ProjectAfterSave, SimpleNamespace(name=str(edited))
    )

    pending = queue.pending(source.server, source.account)
    assert [save.path.read_bytes() for save in pending] == (
        [b"saved with supports"] if dirty else []
    )
    assert queue.lookup(edited) == source


def test_upload_finished_archives_the_project_from_the_queued_context(
    configured, host, tmp_path
):
    from enum import Enum

    from printstash_orca_project_sync import ProjectQueue, ProjectSource

    events = Enum("LifecycleEvent", "UploadFinished NewProject")
    host.bindings.LifecycleEvent = events
    queue = ProjectQueue(tmp_path / "queue")
    selected = tmp_path / "selected.3mf"
    opened_later = tmp_path / "new.3mf"
    selected.write_bytes(b"selected")
    opened_later.write_bytes(b"new project")
    export = tmp_path / "sent.gcode.3mf"
    export.write_bytes(b"printer payload")
    source = ProjectSource("https://printstash.example.test", "test-user", 7)
    queue.bind(selected, source)
    queue.bind(opened_later, ProjectSource(source.server, source.account, 8))
    configured._project_queue = queue
    configured._schedule_project_upload = lambda _config: None
    host.bindings.host = SimpleNamespace(
        plater=lambda: SimpleNamespace(project_path=lambda: str(opened_later))
    )
    configured.on_lifecycle_event(
        events.UploadFinished,
        SimpleNamespace(
            project_path=str(selected),
            file_path=str(export),
            index=1,
            plate_name="Wall mount",
            device_id="http://printer.example:7125",
            remote_path="prints/accepted.gcode.3mf",
            remote_modified=1700000000.25,
            remote_size=len(b"printer payload"),
        ),
    )
    (snapshot,) = queue.pending_prints(source.server, source.account)
    assert snapshot.details["source_id"] == 7
    assert snapshot.details["plate_index"] == 2
    assert snapshot.path.read_bytes() == b"printer payload"


def test_failed_source_does_not_delay_another_project(configured, tmp_path):
    from printstash_orca_project_sync import ProjectQueue, ProjectSource

    queue = ProjectQueue(tmp_path / "queue")
    origin = "https://printstash.example.test"
    for source_id, saves in ((7, [b"A1", b"A2"]), (8, [b"B1"])):
        file = tmp_path / f"project-{source_id}.3mf"
        file.write_bytes(b"original")
        queue.bind(file, ProjectSource(origin, "test-user", source_id))
        for content in saves:
            file.write_bytes(content)
            queue.enqueue(file, file)
    uploaded = []

    def upload_project(save):
        uploaded.append(save.path.read_bytes())
        if save.source.source_id == 7:
            raise OSError("source currently unavailable")
        return 21

    configured._project_client = lambda config: SimpleNamespace(upload=upload_project)
    notices = []
    configured._notify_project = lambda message, retry=None: notices.append(
        (message, retry)
    )
    configured._upload_projects(queue, {"url": origin, "username": "test-user"})

    assert uploaded == [b"A1", b"B1"]
    assert [save.path.read_bytes() for save in queue.pending(origin, "test-user")] == [
        b"A1",
        b"A2",
    ]
    assert len(notices) == 1
    assert callable(notices[0][1])
