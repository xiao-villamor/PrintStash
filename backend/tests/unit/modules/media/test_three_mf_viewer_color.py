"""Use a 3MF viewer color only when its explicit display color is uniform."""

import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from app.modules.media.three_mf_viewer_color import viewer_color


@pytest.fixture
def project(tmp_path: Path):
    def build(model: str, *, palette: list[str] | None = None) -> Path:
        path = tmp_path / "preview.3mf"
        with ZipFile(path, "w") as package:
            package.writestr("3D/3dmodel.model", model)
            if palette is not None:
                package.writestr(
                    "Metadata/project_settings.config",
                    json.dumps({"filament_colour": palette}),
                )
        return path

    return build


class TestViewerColor:
    def test_uses_uniform_material_extension_colors(self, project):
        model = """<model xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
              xmlns:m="http://schemas.microsoft.com/3dmanufacturing/material/2015/02">
          <resources>
            <m:colorgroup id="1"><m:color color="#12AB34FF"/></m:colorgroup>
            <object id="2" pid="1" pindex="0">
              <mesh><triangles><triangle/></triangles></mesh>
            </object>
          </resources>
          <build><item objectid="2"/><item objectid="2"/></build>
        </model>"""

        assert viewer_color(project(model)) == bytes.fromhex("12AB34")

    def test_rejects_mixed_triangle_colors_despite_uniform_slicer_palette(
        self, project
    ):
        model = """<model xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">
          <resources>
            <basematerials id="1">
              <base displaycolor="#12AB34"/><base displaycolor="#ABCDEF"/>
            </basematerials>
            <object id="2" pid="1" pindex="0">
              <mesh><triangles><triangle p2="1"/></triangles></mesh>
            </object>
          </resources>
          <build><item objectid="2"/></build>
        </model>"""

        assert viewer_color(project(model, palette=["#12AB34"])) is None

    def test_uses_slicer_palette_for_cross_part_components(self, project):
        model = """<model xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
              xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06">
          <build><item objectid="2" p:path="/3D/part.model"/></build>
        </model>"""

        assert viewer_color(project(model, palette=["#12AB34"])) == bytes.fromhex(
            "12AB34"
        )

    def test_rejects_ambiguous_color_from_duplicate_model_names(self, project):
        path = project("<model/>", palette=["#12AB34"])
        with ZipFile(path, "a") as package:
            package.writestr("3D/3DMODEL.MODEL", "<model/>")

        assert viewer_color(path) is None

    @pytest.mark.parametrize("model", ["<!DOCTYPE model><model/>", "<invalid"])
    def test_ignores_rejected_color_metadata(self, project, model):
        assert viewer_color(project(model, palette=["#12AB34"])) is None
