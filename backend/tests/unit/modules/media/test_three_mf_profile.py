"""Project settings are bounded evidence from a file, never measured print results."""

from __future__ import annotations

import hashlib
import io
import json
import zipfile

import pytest

from app.modules.media.three_mf_profile import (
    MAX_MODEL_HEAD_BYTES,
    OtherSlicer,
    ProfileError,
    ProjectSlicer,
    read_profile,
    read_slicer,
    read_slicer_identity,
)
from tests.fixtures.three_mf_projects import build_orca_project
from tests.paths import FIXTURES_DIR


def package(tmp_path, settings=None, *, raw=None, slices=None, duplicate=False):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        if settings is not None or raw is not None:
            value = raw if raw is not None else json.dumps(settings)
            archive.writestr("Metadata/project_settings.config", value)
            if duplicate:
                with pytest.warns(UserWarning):
                    archive.writestr("Metadata/project_settings.config", value)
        if slices is not None:
            archive.writestr("Metadata/slice_info.config", slices)
    path = tmp_path / "project.3mf"
    path.write_bytes(output.getvalue())
    return path


class TestReadProfile:
    def test_reads_explicit_project_settings(self, tmp_path):
        path = package(
            tmp_path,
            {
                "print_settings_id": "0.20mm Standard",
                "printer_model": "Bambu Lab P1S",
                "filament_type": ["PLA", "PETG"],
                "nozzle_diameter": ["0.4"],
                "layer_height": "0.2",
                "wall_loops": "2",
                "sparse_infill_density": "15%",
                "machine_start_gcode": "never project arbitrary settings",
            },
        )
        result = read_profile(path)
        assert result is not None
        assert result.name == "0.20mm Standard"
        assert result.printer == "Bambu Lab P1S"
        assert result.materials == ("PLA", "PETG")
        assert result.nozzle_diameters_mm == (0.4,)
        assert result.layer_height_mm == 0.2
        assert result.wall_loops == 2
        assert result.infill_percent == 15
        assert "gcode" not in repr(result)

    def test_preserves_per_plate_estimates(self, tmp_path):
        path = package(
            tmp_path,
            {},
            slices="""<config><plate>
        <metadata key="index" value="2"/><metadata key="prediction" value="600"/>
        <metadata key="weight" value="12.5"/></plate><plate>
        <metadata key="index" value="7"/><metadata key="prediction" value="90"/>
        </plate></config>""",
        )
        result = read_profile(path)
        assert [
            (p.number, p.estimated_seconds, p.filament_grams) for p in result.plates
        ] == [(2, 600, 12.5), (7, 90, None)]

    def test_leaves_absent_fields_unknown(self, tmp_path):
        result = read_profile(package(tmp_path, {}))
        assert result.name is None
        assert result.printer is None
        assert result.materials == ()
        assert result.plates == ()
        assert result.layer_height_mm is None

    def test_skips_unsupported_dialect(self, tmp_path):
        assert read_profile(package(tmp_path)) is None

    def test_rejects_duplicate_members(self, tmp_path):
        with pytest.raises(ProfileError, match="project_profile_malformed"):
            read_profile(package(tmp_path, {}, duplicate=True))

    def test_rejects_parts_whose_names_differ_only_in_case(self, tmp_path):
        path = package(tmp_path, {"layer_height": "0.2"})
        with zipfile.ZipFile(path, "a") as archive:
            archive.writestr("metadata/Project_Settings.config", "{}")

        with pytest.raises(ProfileError, match="project_profile_malformed"):
            read_profile(path)

    def test_reads_a_project_whose_attached_pictures_differ_only_in_case(
        self, tmp_path
    ):
        path = package(tmp_path, {"layer_height": "0.2"})
        with zipfile.ZipFile(path, "a") as archive:
            archive.writestr("Auxiliaries/Profile Pictures/X2D.webp", b"front")
            archive.writestr("Auxiliaries/Profile Pictures/x2d.webp", b"back")

        result = read_profile(path)

        assert result is not None
        assert result.layer_height_mm == 0.2

    def test_rejects_duplicate_json_keys(self, tmp_path):
        with pytest.raises(ProfileError, match="project_profile_malformed"):
            read_profile(
                package(tmp_path, raw='{"layer_height":"0.2","layer_height":"0.3"}')
            )

    @pytest.mark.parametrize(
        "raw",
        [
            "[]",
            "{",
            '{"layer_height":NaN}',
            '{"layer_height":true}',
            '{"filament_type":"PLA"}',
            '{"wall_loops":"2.5"}',
        ],
        ids=[
            "array",
            "invalid-json",
            "nan",
            "boolean",
            "material-shape",
            "fractional-walls",
        ],
    )
    def test_rejects_malformed_settings(self, tmp_path, raw):
        with pytest.raises(ProfileError, match="project_profile_malformed"):
            read_profile(package(tmp_path, raw=raw))

    def test_rejects_dtd(self, tmp_path):
        with pytest.raises(ProfileError, match="project_profile_malformed"):
            read_profile(
                package(
                    tmp_path,
                    {},
                    slices='<!DOCTYPE config [<!ENTITY x SYSTEM "file:///etc/passwd">]><config/>',
                )
            )

    def test_rejects_duplicate_plate_numbers(self, tmp_path):
        with pytest.raises(ProfileError, match="project_profile_malformed"):
            read_profile(
                package(
                    tmp_path,
                    {},
                    slices='<config><plate><metadata key="index" value="1"/></plate><plate><metadata key="index" value="1"/></plate></config>',
                )
            )

    def test_rejects_large_settings(self, tmp_path):
        with pytest.raises(ProfileError, match="project_profile_limits"):
            read_profile(package(tmp_path, raw=b" " * (2 * 1024 * 1024 + 1)))

    def test_preserves_original_bytes(self, tmp_path):
        path = package(tmp_path, {"layer_height": "0.2"})
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        read_profile(path)
        assert hashlib.sha256(path.read_bytes()).hexdigest() == before

    @pytest.mark.parametrize(
        "settings",
        [
            {"print_settings_id": 4},
            {"printer_model": "x" * 513},
            {"filament_type": ["PLA"] * 65},
            {"nozzle_diameter": ["0.4"] * 65},
            {"layer_height": "x" * 513},
            {"infill": 5, "sparse_infill_density": "101%"},
            {"layer_height": "-0.1"},
            {"layer_height": "no-number"},
        ],
        ids=[
            "text-type",
            "long-name",
            "materials-limit",
            "nozzles-limit",
            "long-number",
            "infill-range",
            "negative",
            "not-numeric",
        ],
    )
    def test_refuses_invalid_known_fields(self, tmp_path, settings):
        with pytest.raises(ProfileError):
            read_profile(package(tmp_path, settings))

    def test_preserves_empty_optional_settings(self, tmp_path):
        result = read_profile(
            package(
                tmp_path,
                {
                    "print_settings_id": "",
                    "layer_height": "",
                    "filament_type": ["", "PLA"],
                    "nozzle_diameter": ["", "0.4"],
                },
            )
        )
        assert result.name is None
        assert result.layer_height_mm is None
        assert result.materials == ("PLA",)
        assert result.nozzle_diameters_mm == (0.4,)

    @pytest.mark.parametrize(
        "slices",
        [
            "<broken",
            "<other/>",
            '<config><plate><metadata key="index" value="0"/></plate></config>',
            "<config><plate/></config>",
            '<config><plate><metadata key="index" value="1.5"/></plate></config>',
            '<config><plate><metadata key="index" value="1"/><metadata key="weight" value="2"/><metadata key="weight" value="3"/></plate></config>',
        ],
        ids=[
            "xml",
            "root",
            "zero",
            "missing-index",
            "fractional-index",
            "duplicate-estimate",
        ],
    )
    def test_refuses_ambiguous_plate_estimates(self, tmp_path, slices):
        with pytest.raises(ProfileError, match="project_profile_malformed"):
            read_profile(package(tmp_path, {}, slices=slices))

    def test_bounds_plate_count(self, tmp_path):
        slices = "<config>" + "<plate/>" * 65 + "</config>"
        with pytest.raises(ProfileError, match="project_profile_limits"):
            read_profile(package(tmp_path, {}, slices=slices))

    def test_rejects_excessive_compression(self, tmp_path):
        path = tmp_path / "bomb.3mf"
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("Metadata/project_settings.config", b" " * 500_000)
        with pytest.raises(ProfileError, match="project_profile_limits"):
            read_profile(path)

    def test_bounds_archive_entries(self, tmp_path):
        from app.modules.media import three_mf_package

        path = tmp_path / "entries.3mf"
        with zipfile.ZipFile(path, "w") as archive:
            for index in range(three_mf_package.MAX_ENTRIES + 1):
                archive.writestr(str(index), b"")
        with pytest.raises(ProfileError, match="project_profile_limits"):
            read_profile(path)

    def test_refuses_an_invalid_zip(self, tmp_path):
        path = tmp_path / "invalid.3mf"
        path.write_bytes(b"invalid")
        with pytest.raises(ProfileError, match="project_profile_malformed"):
            read_profile(path)


def saved_by(
    tmp_path, model: str | bytes, *, root: str = "3D/3dmodel.model", settings=None
):
    """A package whose root part is ``model``, read for the slicer that saved it."""
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(root, model)
        if settings is not None:
            archive.writestr("Metadata/project_settings.config", json.dumps(settings))
    path = tmp_path / "project.3mf"
    path.write_bytes(output.getvalue())
    return read_slicer(path)


def model_naming(*applications: str, after: str = "") -> str:
    metadata = "".join(
        f'<metadata name="Application">{application}</metadata>'
        for application in applications
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?><model unit="millimeter">'
        f"{metadata}<resources/>{after}</model>"
    )


class TestReadSlicer:
    def test_padded_orca_alias_with_duplicate_version_tags(self, tmp_path):
        model = model_naming("BambuStudio-02.06.00.51").replace(
            "<resources/>",
            '<metadata name="OrcaSlicer">2.4.0</metadata>' * 2 + "<resources/>",
        )
        assert (
            saved_by(tmp_path, model, settings={"skin_infill_line_width": "110%"})
            is ProjectSlicer.ORCA_SLICER
        )

    @pytest.mark.parametrize(
        ("application", "tags", "settings"),
        [
            ("BambuStudio-02.09.02.65", ("2.5.3",), {}),
            (
                "BambuStudio-02.06.00.51",
                ("2.4.0",),
                {"ensure_vertical_shell_thickness": "enabled"},
            ),
            ("BambuStudio-02.06.00.51", ("2.4.0", "2.5.3"), {}),
            ("BambuStudio-02.09.02.65", (), {"skin_infill_line_width": "110%"}),
            ("OrcaSlicer-2.3.0", (), {"ensure_vertical_shell_thickness": "enabled"}),
        ],
    )
    def test_refuses_conflicting_tags_or_dialect(
        self, tmp_path, application, tags, settings
    ):
        metadata = "".join(
            f'<metadata name="OrcaSlicer">{version}</metadata>' for version in tags
        )
        model = model_naming(application).replace(
            "<resources/>", metadata + "<resources/>"
        )
        with pytest.raises(ProfileError, match="slicer_identity_ambiguous"):
            saved_by(tmp_path, model, settings=settings)

    @pytest.mark.parametrize(
        ("application", "slicer"),
        [
            ("BambuStudio-02.09.02.62", ProjectSlicer.BAMBU_STUDIO),
            ("OrcaSlicer-2.3.0", ProjectSlicer.ORCA_SLICER),
            ("BambuStudio-2.3.2", ProjectSlicer.ORCA_SLICER),
            ("OrcaSlicer", ProjectSlicer.ORCA_SLICER),
        ],
    )
    def test_names_the_slicer_that_saved_the_project(
        self, tmp_path, application, slicer
    ):
        assert saved_by(tmp_path, model_naming(application)) is slicer

    @pytest.mark.parametrize(
        "application",
        ["PrusaSlicer-2.8.1", "Cura-5.0", "orcaslicer-2.3.0", "BambuStudioX-1", ""],
    )
    def test_names_no_slicer_it_cannot_convert(self, tmp_path, application):
        assert saved_by(tmp_path, model_naming(application)) is None

    @pytest.mark.parametrize(
        ("application", "family", "version"),
        [
            ("PrusaSlicer-2.9.8", OtherSlicer.PRUSA_SLICER, "2.9.8"),
            ("Creality_Print V7.3.3", OtherSlicer.CREALITY_PRINT, "7.3.3"),
            ("Cura_SteamEngine 5.14.1", OtherSlicer.CURA, "5.14.1"),
        ],
    )
    def test_identifies_other_slicers_without_offering_conversion(
        self, tmp_path, application, family, version
    ):
        assert saved_by(tmp_path, model_naming(application)) is None
        identity = read_slicer_identity(tmp_path / "project.3mf")
        assert identity is not None
        assert (identity.family, identity.version) == (family, version)

    def test_names_no_slicer_without_an_application(self, tmp_path):
        assert saved_by(tmp_path, model_naming()) is None

    def test_refuses_when_two_applications_disagree(self, tmp_path):
        model = model_naming("OrcaSlicer-2.3.0", "BambuStudio-02.09.02.62")

        with pytest.raises(ProfileError, match="slicer_identity_ambiguous"):
            saved_by(tmp_path, model)

    def test_ignores_metadata_after_the_resources(self, tmp_path):
        model = model_naming(
            after='<metadata name="Application">OrcaSlicer-2.3.0</metadata>'
        )

        assert saved_by(tmp_path, model) is None

    def test_reads_the_root_the_package_relationship_names(self, tmp_path):
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            archive.writestr(
                "_rels/.rels",
                '<Relationships><Relationship Id="r" Target="/3D/main.model" '
                'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>'
                "</Relationships>",
            )
            archive.writestr("3D/main.model", model_naming("OrcaSlicer-2.3.0"))
            archive.writestr("3D/3dmodel.model", model_naming("BambuStudio-01"))
        path = tmp_path / "project.3mf"
        path.write_bytes(output.getvalue())

        assert read_slicer(path) is ProjectSlicer.ORCA_SLICER

    def test_names_no_slicer_without_a_model_part(self, tmp_path):
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            archive.writestr("Metadata/project_settings.config", "{}")
        path = tmp_path / "project.3mf"
        path.write_bytes(output.getvalue())

        assert read_slicer(path) is None

    def test_refuses_a_document_type_declaration(self, tmp_path):
        model = '<!DOCTYPE model [<!ENTITY a "b">]>' + model_naming("OrcaSlicer-2")

        with pytest.raises(ProfileError):
            saved_by(tmp_path, model)

    def test_refuses_an_archive_that_is_not_a_zip(self, tmp_path):
        path = tmp_path / "project.3mf"
        path.write_bytes(b"not a zip")

        with pytest.raises(ProfileError):
            read_slicer(path)

    def test_a_profile_names_the_slicer(self, tmp_path):
        path = tmp_path / "project.3mf"
        path.write_bytes(build_orca_project())

        profile = read_profile(path)

        assert profile is not None
        assert profile.slicer is ProjectSlicer.ORCA_SLICER
        assert read_slicer_identity(path).version == profile.slicer_version == "2.3.0"


class TestSlicerCorpus:
    @pytest.mark.parametrize(
        ("name", "family", "version"),
        [
            ("orca-2.3.0", ProjectSlicer.ORCA_SLICER, "2.3.0"),
            ("orca-2.3.2", ProjectSlicer.ORCA_SLICER, "2.3.2"),
            ("orca-2.4.0", ProjectSlicer.ORCA_SLICER, "2.4.0"),
            ("orca-2.5.3", ProjectSlicer.ORCA_SLICER, "2.5.3"),
            ("bambu-02.09.02.65", ProjectSlicer.BAMBU_STUDIO, "02.09.02.65"),
            ("bambu-resaved-by-orca", ProjectSlicer.ORCA_SLICER, "2.5.3"),
        ],
    )
    def test_identifies_the_actual_slicer_that_saved_the_project(
        self, name, family, version
    ):
        source = FIXTURES_DIR / "project-conversion" / f"{name}.3mf"
        identity = read_slicer_identity(source)
        assert identity is not None
        assert (identity.family, identity.version) == (family, version)
        profile = read_profile(source)
        assert profile is not None
        assert (profile.slicer, profile.slicer_version) == (family, version)

    def test_refuses_a_bambu_resave_with_a_stale_orca_tag(self):
        source = FIXTURES_DIR / "project-conversion" / "orca-resaved-by-bambu.3mf"
        with pytest.raises(ProfileError, match="slicer_identity_ambiguous"):
            read_slicer(source)


def tagged(application: str | None, *orca: str) -> str:
    """A root part naming ``application`` with the given OrcaSlicer version tags."""
    tags = "".join(
        f'<metadata name="OrcaSlicer">{version}</metadata>' for version in orca
    )
    applications = () if application is None else (application,)
    return model_naming(*applications).replace("<resources/>", tags + "<resources/>")


class TestSlicerAmbiguity:
    @pytest.mark.parametrize(
        ("model", "settings"),
        [
            (tagged(None, "2.3.0"), None),
            (tagged("PrusaSlicer-2.9.8", "2.3.0"), None),
            (tagged("Cura", "2.3.0"), None),
            (tagged("OrcaSlicer-abc"), None),
            (tagged("OrcaSlicer-2.3.0", "2.4.0"), None),
            (tagged("BambuStudio-02.06.00.51", "abc"), None),
            (tagged("Unknown-1.0", "2.3.0"), None),
            (tagged("BambuStudio-02.09.02.62"), {"version": "02.09.02.61"}),
            (model_naming("é"), None),
            (
                '<model><metadata name="Application">OrcaSlicer<b/></metadata>'
                "<resources/></model>",
                None,
            ),
        ],
        ids=[
            "orca-tag-without-application",
            "other-slicer-with-orca-tag",
            "cura-with-orca-tag",
            "invalid-orca-version",
            "orca-tag-disagrees",
            "invalid-orca-tag-on-bambu",
            "unknown-application-with-orca-tag",
            "bambu-settings-version-disagrees",
            "non-ascii-application",
            "nested-application",
        ],
    )
    def test_refuses_contradicting_identity(self, tmp_path, model, settings):
        with pytest.raises(ProfileError, match="slicer_identity_ambiguous"):
            saved_by(tmp_path, model, settings=settings)

    def test_identifies_cura_by_its_bare_name(self, tmp_path):
        saved_by(tmp_path, model_naming("Cura"))

        identity = read_slicer_identity(tmp_path / "project.3mf")

        assert identity is not None
        assert (identity.family, identity.version) == (OtherSlicer.CURA, None)

    def test_names_no_slicer_for_another_root_element(self, tmp_path):
        assert (
            saved_by(
                tmp_path,
                '<package><metadata name="Application">OrcaSlicer</metadata></package>',
            )
            is None
        )

    def test_reads_a_root_part_without_resources(self, tmp_path):
        model = (
            '<model><metadata name="Application">OrcaSlicer-2.3.0</metadata></model>'
        )

        assert saved_by(tmp_path, model) is ProjectSlicer.ORCA_SLICER

    def test_ignores_metadata_nested_below_the_root(self, tmp_path):
        model = (
            '<model><build><metadata name="Application">OrcaSlicer-2.3.0</metadata>'
            "</build><resources/></model>"
        )

        assert saved_by(tmp_path, model) is None

    def test_reads_the_slicer_behind_a_long_description(self, tmp_path):
        model = model_naming("BambuStudio-02.04.00.70").replace(
            "<resources/>",
            f'<metadata name="Description">{"&lt;p&gt;" * 40_000}</metadata><resources/>',
        )

        assert saved_by(tmp_path, model) is ProjectSlicer.BAMBU_STUDIO

    def test_refuses_metadata_beyond_the_header_limit(self, tmp_path):
        model = model_naming("BambuStudio-02.04.00.70").replace(
            "<resources/>",
            f'<metadata name="Description">{"x" * MAX_MODEL_HEAD_BYTES}</metadata>',
        )

        with pytest.raises(ProfileError, match="slicer_identity_ambiguous"):
            saved_by(tmp_path, model)

    def test_refuses_malformed_markup(self, tmp_path):
        with pytest.raises(ProfileError, match="malformed"):
            saved_by(tmp_path, "<model><a></b></model>")
