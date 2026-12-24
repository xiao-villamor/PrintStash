"""Native configuration is a narrow immutable projection of resolved settings."""

from contextlib import contextmanager

import pytest

from app.core import native_settings
from app.core.config import _overlay
from app.core.config import settings as application_settings


@pytest.fixture(autouse=True)
def fresh_projection(monkeypatch):
    monkeypatch.setattr(native_settings, "_snapshot", None)


class TestCapture:
    @pytest.mark.parametrize("value", [object(), float("inf")])
    def test_rejects_non_scalar_override(self, monkeypatch, value):
        monkeypatch.setitem(_overlay, "model_thumbnail_width", value)

        with pytest.raises(ValueError, match="invalid native setting value"):
            native_settings.capture()

    def test_captures_the_completed_reload(self, monkeypatch):
        from app.core import config

        updated = {"model_thumbnail_width": 640, "max_render_jobs": 3}
        partial = {"model_thumbnail_width": 320, "max_render_jobs": 1}

        @contextmanager
        def finish_reload():
            partial.update(updated)
            yield

        monkeypatch.setattr(config, "_overlay", partial)
        monkeypatch.setattr(config, "_overlay_lock", finish_reload())

        values = native_settings.capture()

        assert {key: values[key] for key in updated} == updated

    def test_worker_receives_the_3mf_cover_preference(self, monkeypatch):
        monkeypatch.setitem(_overlay, "prefer_rendered_3mf_preview", False)

        assert native_settings.capture()["prefer_rendered_3mf_preview"] is False

    def test_captures_runtime_overrides(self, monkeypatch):
        monkeypatch.setitem(_overlay, "model_thumbnail_width", 640)

        values = native_settings.capture()

        assert values["model_thumbnail_width"] == 640
        assert (
            values["mesh_worker_timeout_seconds"]
            == application_settings.mesh_worker_timeout_seconds
        )
        assert "jwt_secret" not in values
        assert "db_url" not in values
        assert "storage_provider_config" not in values

    def test_parent_reads_current_effective_values(self, monkeypatch):
        monkeypatch.setitem(_overlay, "model_thumbnail_width", 320)
        assert native_settings.settings.model_thumbnail_width == 320
        monkeypatch.setitem(_overlay, "model_thumbnail_width", 640)
        assert native_settings.settings.model_thumbnail_width == 640

    def test_none_override_retains_the_frozen_value(self, monkeypatch):
        monkeypatch.setitem(_overlay, "model_thumbnail_width", None)
        assert (
            native_settings.capture()["model_thumbnail_width"]
            == application_settings.frozen.model_thumbnail_width
        )

    def test_supersample_crosses_as_its_wire_value(self, monkeypatch):
        from printstash_core.mesh.preview_profile import ThumbnailSupersample

        monkeypatch.setitem(
            _overlay, "model_thumbnail_supersample", ThumbnailSupersample.X1_5
        )
        values = native_settings.capture()

        assert values["model_thumbnail_supersample"] == "1.5x"
        native_settings.install(values)
        assert native_settings.settings.model_thumbnail_supersample == "1.5x"


class TestInstall:
    def test_preserves_automatic_adapter_selection(self):
        values = native_settings.capture()
        values["compute_adapter"] = None
        native_settings.install(values)
        assert native_settings.settings.compute_adapter is None

    def test_keeps_a_detached_immutable_projection(self, monkeypatch):
        values = native_settings.capture()
        values["model_thumbnail_width"] = 640
        native_settings.install(values)
        values["model_thumbnail_width"] = 320
        monkeypatch.setitem(_overlay, "model_thumbnail_width", 1280)

        assert native_settings.installed()
        assert native_settings.settings.model_thumbnail_width == 640
        captured = native_settings.capture()
        captured["model_thumbnail_width"] = 96
        assert native_settings.settings.model_thumbnail_width == 640
        with pytest.raises(TypeError, match="read-only"):
            native_settings.settings.model_thumbnail_width = 32

    @pytest.mark.parametrize(
        "defect", ["missing", "extra", "nonfinite", "object", "list"]
    )
    def test_refuses_an_invalid_projection(self, defect):
        values = native_settings.capture()
        if defect == "missing":
            values.pop("model_thumbnail_width")
        elif defect == "extra":
            values["unexpected"] = 1
        elif defect == "nonfinite":
            values["mesh_memory_budget_fraction"] = float("nan")
        elif defect == "object":
            values["model_thumbnail_width"] = object()
        else:
            values = []

        with pytest.raises(ValueError, match="invalid native"):
            native_settings.install(values)
        assert not native_settings.installed()

    def test_refuses_reinstallation(self):
        values = native_settings.capture()
        native_settings.install(values)
        with pytest.raises(RuntimeError, match="already installed"):
            native_settings.install(values)

    def test_refuses_undeclared_worker_configuration(self):
        native_settings.install(native_settings.capture())
        with pytest.raises(AttributeError, match="jwt_secret"):
            _ = native_settings.settings.jwt_secret
