"""A test that imports ``printstash_native`` leaves no adapter holding it.

PR lanes run without the native module, so a derivative group that needs it
applies to no Artifact there. An adapter that loaded the module while another
test made it importable kept it after that test, and a later test in the same
worker saw the viewer mesh owed for every upload.
"""

from __future__ import annotations

import pytest

from app.modules.media import native_entry, viewer_mesh
from tests.fixtures.native_extension import importable
from tests.fixtures.native_extension import (
    native_extension_dir as native_extension_dir,
)


class TestImportableBlock:
    def test_an_adapter_loaded_inside_the_block_forgets_the_module(
        self, native_extension_dir, monkeypatch
    ):
        monkeypatch.setattr(viewer_mesh.ENCODER, "_module", native_entry._UNLOADED)
        with pytest.MonkeyPatch.context() as block:
            with importable(block, native_extension_dir):
                assert viewer_mesh.available()

        assert not viewer_mesh.available()
