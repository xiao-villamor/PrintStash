"""A native entry keeps no module a test made importable for itself.

PR lanes run without the native module, so a derivative group that needs it
applies to no Artifact there. An adapter that loaded the module while another
test made it importable kept it after that test, and a later test in the same
worker saw the viewer mesh owed for every upload.
"""

from __future__ import annotations

import pytest
from printstash_core.mesh.measurements import VolumeMeasured

from app.modules.media import native_entry, native_render, viewer_mesh
from app.modules.media.mesh_contracts import ThumbnailRequest
from app.modules.media.mesh_telemetry import NativeRenderState
from app.modules.media.thumbnail_engine import ThumbnailEngine
from tests.factories.geometry import three_mf
from tests.fixtures.native_extension import importable
from tests.fixtures.native_extension import (
    native_extension_dir as native_extension_dir,
)
from tests.fixtures.native_extension import (
    without_native_extension as without_native_extension,
)


class TestNativeEntry:
    def test_an_adapter_loaded_inside_the_block_forgets_the_module(
        self, native_extension_dir, monkeypatch
    ):
        monkeypatch.setattr(viewer_mesh.ENCODER, "_module", native_entry._UNLOADED)
        with pytest.MonkeyPatch.context() as block:
            with importable(block, native_extension_dir):
                assert viewer_mesh.available()

        assert not viewer_mesh.available()


@pytest.mark.usefixtures("without_native_extension")
class TestNativeRenderIsolation:
    @pytest.mark.parametrize("probed", [False, True], ids=["cold", "reference"])
    def test_restores_the_renderer_after_a_native_import(
        self, native_extension_dir, monkeypatch, probed
    ):
        if probed:
            assert native_render.kernels() is None
        before = native_render.counters()

        with importable(monkeypatch, native_extension_dir):
            module = native_render.kernels()
            assert module is not None
            native_render.warm(lambda _: native_render.StudioCheck.ROTATION)
            assert (
                native_render.template_checks(module)
                == native_render.StudioCheck.ROTATION
            )

        assert native_render.counters() == before
        assert native_render.template_checks(module) is None
        assert native_render.kernels() is None

    @pytest.mark.parametrize("fingerprint", [False, True])
    def test_preserves_the_3mf_preview_across_renderers(
        self, tmp_path, native_extension_dir, monkeypatch, fingerprint
    ):
        source = tmp_path / "plate.3mf"
        source.write_bytes(three_mf())
        request = ThumbnailRequest(source, include_fingerprint=fingerprint)

        with importable(monkeypatch, native_extension_dir):
            native = ThumbnailEngine().generate(request)
            assert native_render.counters().state is NativeRenderState.NATIVE
        reference = ThumbnailEngine().generate(request)

        assert native_render.counters().state is NativeRenderState.MISSING
        assert native.image is not None
        assert native.image == reference.image
        assert native.volume == reference.volume == VolumeMeasured(1000.0)
