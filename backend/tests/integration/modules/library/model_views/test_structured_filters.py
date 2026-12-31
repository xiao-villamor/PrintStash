"""Filtering the library, where the answer must come from one artifact.

The library filters look independent and are not. A model with a PLA mesh and a
PETG G-code file matches "material = PLA" and "material = PETG" separately, but it
must **not** match a query for both — the two facts live on different artifacts,
and a filter that ANDs across them claims a combination that does not exist.

That is the property most of this file defends, and it is invisible in a single
filter: it only appears when two are combined, which is exactly how a user
searches.

The rest are the boundaries each filter has: a date window that includes its
edges, `printed=false` meaning "never printed" rather than "no rows", a tag
matched by slug rather than display name (two tags can render alike), and a
storage filter that distinguishes external from vault-owned rather than treating
absence as either.

These run against real rows because the filters are SQL. A mocked query would
assert the shape of the SQL rather than what it returns, which is the one thing
that matters here.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlmodel import Session

import app.modules.library.model_views.facets as models_facets
import app.modules.library.model_views.listing as models_listing
import app.modules.library.model_views.statistics as models_statistics
from app.db.models import (
    File,
    FileRevisionStatus,
    FileType,
    PrinterFile,
    PrintJobState,
    Tag,
)
from app.schemas.models import ModelFilters
from tests.factories import (
    build_collection,
    build_file,
    build_model,
    build_print_job,
    build_printer,
    build_tag,
    build_user,
    tag_collection,
    tag_file,
    tag_model,
)


class TestListItems:
    @pytest.mark.parametrize(
        ("bounds", "expected"),
        [
            pytest.param(
                {"min_mm": 25}, ["At the limit", "Above the limit"], id="minimum"
            ),
            pytest.param(
                {"max_mm": 25}, ["Below the limit", "At the limit"], id="maximum"
            ),
            pytest.param({"min_mm": 25, "max_mm": 25}, ["At the limit"], id="exact"),
        ],
    )
    def test_bounds_the_model_extent_using_its_latest_measured_mesh(
        self, db_session, make_user, make_model, make_file, bounds, expected
    ):
        user = make_user(superuser=True)
        for label, width in (
            ("Below the limit", 20),
            ("At the limit", 25),
            ("Above the limit", 30),
        ):
            model = make_model(label)
            make_file(
                model,
                file_type=FileType.STL,
                metadata={"bbox_x_mm": 50, "bbox_y_mm": 10, "bbox_z_mm": 1},
            )
            make_file(
                model,
                file_type=FileType.STL,
                metadata={"bbox_x_mm": width, "bbox_y_mm": 10, "bbox_z_mm": 1},
            )
        make_model("Unmeasured")

        rows = models_listing.list_items(
            db_session, user, filters=ModelFilters.model_validate({"extent_x": bounds})
        )

        assert {row.name for row in rows} == set(expected)

    def test_excludes_models_with_effective_tags_from_untagged_search(
        self, db_session, make_user, make_model, make_tag, tag_model
    ):
        user = make_user(superuser=True)
        untagged = make_model("Untagged")
        tag_model(make_model("Tagged"), make_tag("bracket"))

        rows = models_listing.list_items(
            db_session, user, filters=ModelFilters(untagged=True)
        )

        assert [row.id for row in rows] == [untagged.id]

    @pytest.mark.parametrize("placed_on", ["artifact", "folder", "parent-folder"])
    def test_a_tag_a_model_inherits_makes_it_tagged(self, db_session, placed_on):
        user = build_user(db_session, superuser=True)
        parent = build_collection(db_session, "Parent")
        folder = build_collection(db_session, "Folder", parent=parent)
        untagged = build_model(db_session, "Untagged")
        artifact = build_file(
            db_session, build_model(db_session, "Tagged", collection=folder)
        )
        tag = build_tag(db_session)
        if placed_on == "artifact":
            tag_file(db_session, artifact, tag)
        else:
            tag_collection(db_session, folder if placed_on == "folder" else parent, tag)

        rows = models_listing.list_items(
            db_session, user, filters=ModelFilters(untagged=True)
        )

        assert [row.id for row in rows] == [untagged.id]

    @pytest.mark.parametrize("trashed", ["tag", "folder-tag", "artifact"])
    def test_a_trashed_tag_source_leaves_a_model_untagged(self, db_session, trashed):
        user = build_user(db_session, superuser=True)
        folder = build_collection(db_session, "Folder")
        model = build_model(db_session, collection=folder)
        if trashed == "artifact":
            artifact = build_file(db_session, model, trashed=True)
            tag_file(db_session, artifact, build_tag(db_session))
        else:
            tag = build_tag(db_session, deleted_at=datetime(2026, 1, 1))
            if trashed == "tag":
                tag_model(db_session, model, tag)
            else:
                tag_collection(db_session, folder, tag)

        rows = models_listing.list_items(
            db_session, user, filters=ModelFilters(untagged=True)
        )

        assert [row.id for row in rows] == [model.id]

    def test_structured_filters_require_metadata_on_same_artifact(
        self,
        db_session: Session,
    ) -> None:
        user = build_user(db_session, "filter-admin", superuser=True)
        db_session.add(user)
        db_session.commit()
        db_session.refresh(user)
        split = build_model(db_session, "Split")
        build_file(
            db_session,
            split,
            filename="split.stl",
            file_type=FileType.STL,
            metadata={"material_type": "PLA"},
        )
        build_file(
            db_session,
            split,
            filename="split.gcode",
            file_type=FileType.GCODE,
            status=FileRevisionStatus.KNOWN_GOOD,
            metadata={"material_type": "PETG"},
        )
        same = build_model(db_session, "Same")
        build_file(
            db_session,
            same,
            filename="same.gcode",
            file_type=FileType.GCODE,
            status=FileRevisionStatus.KNOWN_GOOD,
            metadata={"material_type": "PLA"},
        )

        rows = models_listing.list_items(
            db_session,
            user,
            filters=ModelFilters(
                file_type=[FileType.GCODE],
                material_type=["PLA"],
                revision_status=[FileRevisionStatus.KNOWN_GOOD],
            ),
        )
        assert [row.id for row in rows] == [same.id]

    def test_storage_filter_single_value_matches_external_only(
        self, db_session: Session
    ) -> None:
        user = build_user(db_session, "storage-admin", superuser=True)
        external = build_model(db_session, "External")
        build_file(db_session, external, filename="e.stl", file_type=FileType.STL)
        vault = build_model(db_session, "Vault")
        build_file(db_session, vault, filename="v.stl", file_type=FileType.STL)
        ext_file = db_session.exec(
            __import__("sqlmodel").select(File).where(File.model_id == external.id)
        ).first()
        ext_file.is_external = True
        db_session.add(ext_file)
        db_session.commit()

        rows = models_listing.list_items(
            db_session, user, filters=ModelFilters(storage=["external"])
        )
        assert [row.id for row in rows] == [external.id]

    def test_the_uploaded_filters_bound_the_window_at_both_ends(
        self, db_session: Session
    ) -> None:
        user = build_user(db_session, "uploaded-admin", superuser=True)
        early = build_model(db_session, "Early")
        late = build_model(db_session, "Late")
        early_file = build_file(
            db_session, early, filename="early.stl", file_type=FileType.STL
        )
        late_file = build_file(
            db_session, late, filename="late.stl", file_type=FileType.STL
        )
        early_file.uploaded_at = datetime(2020, 1, 1, tzinfo=timezone.utc)
        late_file.uploaded_at = datetime(2030, 1, 1, tzinfo=timezone.utc)
        db_session.add(early_file)
        db_session.add(late_file)
        db_session.commit()

        after = models_listing.list_items(
            db_session,
            user,
            filters=ModelFilters(
                uploaded_after=datetime(2025, 1, 1, tzinfo=timezone.utc)
            ),
        )
        assert [row.id for row in after] == [late.id]

        before = models_listing.list_items(
            db_session,
            user,
            filters=ModelFilters(
                uploaded_before=datetime(2025, 1, 1, tzinfo=timezone.utc)
            ),
        )
        assert [row.id for row in before] == [early.id]

    def test_the_printed_filter_selects_each_side(self, db_session: Session) -> None:
        user = build_user(db_session, "printed-admin", superuser=True)
        printed = build_model(db_session, "Printed")
        unprinted = build_model(db_session, "Unprinted")
        printed_file = build_file(
            db_session, printed, filename="p.gcode", file_type=FileType.GCODE
        )
        build_print_job(
            db_session,
            printed_file,
            remote_filename="p.gcode",
            state=PrintJobState.COMPLETED,
        )
        db_session.commit()

        was_printed = models_listing.list_items(
            db_session, user, filters=ModelFilters(printed=True)
        )
        assert [row.id for row in was_printed] == [printed.id]

        never_printed = models_listing.list_items(
            db_session, user, filters=ModelFilters(printed=False)
        )
        assert unprinted.id in [row.id for row in never_printed]
        assert printed.id not in [row.id for row in never_printed]

    def test_print_outcome_filter(self, db_session: Session) -> None:
        user = build_user(db_session, "outcome-admin", superuser=True)
        failed = build_model(db_session, "FailedModel")
        completed = build_model(db_session, "CompletedModel")
        failed_file = build_file(
            db_session, failed, filename="f.gcode", file_type=FileType.GCODE
        )
        completed_file = build_file(
            db_session, completed, filename="c.gcode", file_type=FileType.GCODE
        )
        build_print_job(
            db_session,
            failed_file,
            remote_filename="f.gcode",
            state=PrintJobState.FAILED,
        )
        build_print_job(
            db_session,
            completed_file,
            remote_filename="c.gcode",
            state=PrintJobState.COMPLETED,
        )
        db_session.commit()

        rows = models_listing.list_items(
            db_session, user, filters=ModelFilters(print_outcome=[PrintJobState.FAILED])
        )
        assert [row.id for row in rows] == [failed.id]

    def test_tag_filter_matches_by_slug(self, db_session: Session) -> None:
        user = build_user(db_session, "tag-admin", superuser=True)
        tagged = build_model(db_session, "Tagged")
        untagged = build_model(db_session, "Untagged")
        tag = Tag(name="Functional", slug="functional")
        db_session.add(tag)
        db_session.commit()
        db_session.refresh(tag)
        from app.db.models import ModelTagLink

        db_session.add(ModelTagLink(model_id=tagged.id, tag_id=tag.id))
        db_session.commit()

        rows = models_listing.list_items(
            db_session, user, filters=ModelFilters(tag=["functional"])
        )
        ids = {row.id for row in rows}
        assert tagged.id in ids
        assert untagged.id not in ids

    def test_printer_presence_any_matches_models_present_on_a_printer(
        self,
        db_session: Session,
    ) -> None:
        user = build_user(db_session, "presence-admin", superuser=True)
        present = build_model(db_session, "Present")
        absent = build_model(db_session, "Absent")
        present_file = build_file(
            db_session, present, filename="present.gcode", file_type=FileType.GCODE
        )
        printer = build_printer(
            db_session, name="Fleet1", moonraker_url="http://10.0.0.1:7125"
        )
        db_session.add(
            PrinterFile(
                printer_id=printer.id,
                file_id=present_file.id,
                remote_filename="present.gcode",
            )
        )
        db_session.commit()

        rows = models_listing.list_items(
            db_session, user, filters=ModelFilters(printer_presence="any")
        )
        ids = {row.id for row in rows}
        assert present.id in ids
        assert absent.id not in ids

    def test_direct_filter_with_collection_restricts_to_exact_path(
        self,
        db_session: Session,
    ) -> None:
        user = build_user(db_session, "direct-admin", superuser=True)
        parent = build_collection(
            db_session, name="Parent", slug="parent", path="parent"
        )
        child = build_collection(
            db_session, name="Child", slug="child", path="parent/child"
        )
        db_session.add(parent)
        db_session.commit()
        db_session.refresh(parent)
        db_session.refresh(child)
        direct_model = build_model(
            db_session,
            name="Direct",
            slug="direct",
            hash="b" * 64,
            collection_id=parent.id,
        )
        build_model(
            db_session,
            name="Nested",
            slug="nested",
            hash="c" * 64,
            collection_id=child.id,
        )
        db_session.add(direct_model)
        db_session.commit()
        db_session.refresh(direct_model)

        rows = models_listing.list_items(
            db_session, user, filters=ModelFilters(collection="parent", direct=True)
        )
        assert [row.id for row in rows] == [direct_model.id]

    def test_direct_filter_without_collection_matches_uncategorised_only(
        self,
        db_session: Session,
    ) -> None:
        user = build_user(db_session, "direct-admin2", superuser=True)
        col = build_collection(db_session, name="Cat", slug="cat", path="cat")
        categorised = build_model(
            db_session,
            name="Categorised",
            slug="categorised",
            hash="d" * 64,
            collection_id=col.id,
        )
        uncategorised = build_model(
            db_session, name="Uncategorised", slug="uncategorised", hash="e" * 64
        )
        db_session.add(categorised)
        db_session.commit()
        db_session.refresh(uncategorised)

        rows = models_listing.list_items(
            db_session, user, filters=ModelFilters(direct=True)
        )
        ids = {row.id for row in rows}
        assert uncategorised.id in ids
        assert categorised.id not in ids

    def test_indirect_collection_filter_includes_descendants(
        self, db_session: Session
    ) -> None:
        user = build_user(db_session, "indirect-admin", superuser=True)
        parent = build_collection(
            db_session, name="Parent2", slug="parent2", path="parent2"
        )
        child = build_collection(
            db_session, name="Child2", slug="child2", path="parent2/child2"
        )
        db_session.add(parent)
        db_session.commit()
        db_session.refresh(parent)
        db_session.refresh(child)
        direct_model = build_model(
            db_session,
            name="Direct2",
            slug="direct2",
            hash="f" * 64,
            collection_id=parent.id,
        )
        nested_model = build_model(
            db_session,
            name="Nested2",
            slug="nested2",
            hash="1" * 64,
            collection_id=child.id,
        )
        db_session.add(direct_model)
        db_session.commit()

        rows = models_listing.list_items(
            db_session, user, filters=ModelFilters(collection="parent2")
        )
        ids = {row.id for row in rows}
        assert direct_model.id in ids
        assert nested_model.id in ids

    def test_the_slicer_metadata_filters_narrow_by_exact_value(
        self, db_session: Session
    ) -> None:
        user = build_user(db_session, "slicer-admin", superuser=True)
        orca = build_model(db_session, "Orca")
        prusa = build_model(db_session, "Prusa")
        build_file(
            db_session,
            orca,
            filename="orca.gcode",
            file_type=FileType.GCODE,
            metadata={"slicer_name": "OrcaSlicer", "printer_model": "Voron 2.4"},
        )
        build_file(
            db_session,
            prusa,
            filename="prusa.gcode",
            file_type=FileType.GCODE,
            metadata={"slicer_name": "PrusaSlicer", "printer_model": "MK4"},
        )

        by_slicer = models_listing.list_items(
            db_session, user, filters=ModelFilters(slicer_name=["orcaslicer"])
        )
        assert [row.id for row in by_slicer] == [orca.id]

        by_printer = models_listing.list_items(
            db_session, user, filters=ModelFilters(printer_model=["mk4"])
        )
        assert [row.id for row in by_printer] == [prusa.id]

    def test_list_items_picks_newest_version_mesh_file_for_preview(
        self,
        db_session: Session,
    ) -> None:
        user = build_user(db_session, "mesh-admin", superuser=True)
        model = build_model(db_session, "MeshPreview")
        v1 = build_file(
            db_session,
            model,
            path="v1.stl",
            filename="v1.stl",
            file_type=FileType.STL,
            size_bytes=1,
            sha256="1" * 64,
        )
        v2 = build_file(
            db_session,
            model,
            path="v2.stl",
            filename="v2.stl",
            file_type=FileType.STL,
            version=2,
            size_bytes=1,
            sha256="2" * 64,
        )
        db_session.add(v1)
        db_session.commit()
        db_session.refresh(v2)

        rows = models_listing.list_items(db_session, user, limit=100)
        row = next(r for r in rows if r.id == model.id)
        assert row.mesh_file_id == v2.id


# --------------------------------------------------------------------------- #
# _apply_structured_filters — storage / uploaded window / slicer / printer_model
# --------------------------------------------------------------------------- #


# --------------------------------------------------------------------------- #
# _filtered_stmt — direct/indirect collection scoping, tags, printer presence
# --------------------------------------------------------------------------- #


# --------------------------------------------------------------------------- #
# list_items — mesh preview file id (first live mesh file wins)
# --------------------------------------------------------------------------- #


# --------------------------------------------------------------------------- #
# print_statistics — invalid period falls back to "30d"
# --------------------------------------------------------------------------- #


class TestFacets:
    def test_facets_count_distinct_models(self, db_session: Session) -> None:
        user = build_user(db_session, "facet-admin", superuser=True)
        db_session.add(user)
        db_session.commit()
        db_session.refresh(user)
        model = build_model(db_session, "Facet")
        build_file(
            db_session,
            model,
            filename="one.stl",
            file_type=FileType.STL,
            metadata={"material_type": "PLA"},
        )
        build_file(
            db_session,
            model,
            filename="two.stl",
            file_type=FileType.STL,
            status=FileRevisionStatus.KNOWN_GOOD,
            metadata={"material_type": "PLA"},
        )
        result = models_facets.facets(db_session, user, ModelFilters())
        assert (
            next(item.count for item in result.material_type if item.value == "PLA")
            == 1
        )
        assert [item.model_dump() for item in result.file_type] == [
            {"value": "stl", "count": 1}
        ]
        assert [item.model_dump() for item in result.revision_status] == [
            {"value": "known_good", "count": 1}
        ]
        assert [item.model_dump() for item in result.storage] == [
            {"value": "vault", "count": 1}
        ]
        assert [item.model_dump() for item in result.printed] == [
            {"value": "yes", "count": 0},
            {"value": "no", "count": 1},
        ]

    def test_an_underived_model_adds_no_metadata_facet(
        self, db_session: Session
    ) -> None:
        # Its metadata has not been derived yet: it has no material, rather
        # than an empty one counted as a value.
        user = build_user(db_session, "facet-pending", superuser=True)
        build_file(db_session, build_model(db_session, "Pending"), filename="p.gcode")

        result = models_facets.facets(db_session, user, ModelFilters())

        assert result.material_type == []
        assert result.slicer_name == []

    def test_a_material_filter_never_matches_an_underived_model(
        self, db_session: Session
    ) -> None:
        user = build_user(db_session, "filter-pending", superuser=True)
        pending = build_model(db_session, "Pending")
        build_file(db_session, pending, filename="p.gcode", file_type=FileType.GCODE)
        known = build_model(db_session, "Known")
        build_file(
            db_session,
            known,
            filename="k.gcode",
            file_type=FileType.GCODE,
            metadata={"material_type": "PLA"},
        )

        result = models_facets.facets(
            db_session, user, ModelFilters(material_type=["PLA"])
        )

        # Only the known model is inside the filter the counts describe.
        assert [item.model_dump() for item in result.file_type] == [
            {"value": "gcode", "count": 1}
        ]


class TestDisjunctiveFacets:
    def _library(self, db_session: Session):
        user = build_user(db_session, "disjunctive", superuser=True)
        stl = build_model(db_session, "Stl only")
        build_file(db_session, stl, filename="a.stl", file_type=FileType.STL)
        step = build_model(db_session, "Step only")
        build_file(db_session, step, filename="b.step", file_type=FileType.STEP)
        both = build_model(db_session, "Both")
        build_file(db_session, both, filename="c.stl", file_type=FileType.STL)
        build_file(db_session, both, filename="c.step", file_type=FileType.STEP)
        return user

    def test_a_selected_group_still_offers_its_siblings(
        self, db_session: Session
    ) -> None:
        user = self._library(db_session)

        result = models_facets.facets(
            db_session, user, ModelFilters(file_type=[FileType.STEP])
        )

        assert {item.value: item.count for item in result.file_type} == {
            "step": 2,
            "stl": 2,
        }

    def test_other_groups_are_still_counted_under_the_selection(
        self, db_session: Session
    ) -> None:
        user = self._library(db_session)
        build_file(
            db_session,
            build_model(db_session, "Elsewhere"),
            filename="d.gcode",
            file_type=FileType.GCODE,
            metadata={"material_type": "PETG"},
        )

        result = models_facets.facets(
            db_session, user, ModelFilters(file_type=[FileType.STEP])
        )

        assert result.material_type == []
        assert result.storage[0].count == 2

    def test_an_unselected_group_is_counted_once_as_before(
        self, db_session: Session
    ) -> None:
        user = self._library(db_session)

        result = models_facets.facets(db_session, user, ModelFilters())

        assert {item.value: item.count for item in result.file_type} == {
            "step": 2,
            "stl": 2,
        }

    def test_printed_is_widened_the_same_way(self, db_session: Session) -> None:
        user = self._library(db_session)

        result = models_facets.facets(db_session, user, ModelFilters(printed=False))

        assert {item.value: item.count for item in result.printed} == {
            "yes": 0,
            "no": 3,
        }


class TestPrintStatistics:
    def test_print_statistics_invalid_period_defaults_to_30d(
        self, db_session: Session
    ) -> None:
        result = models_statistics.print_statistics(
            db_session, models_statistics.stats_window("not-a-real-period")
        )
        assert result.period == "30d"


class TestPrintHistoryFilters:
    def test_requires_one_job_for_the_combined_history_predicates(
        self, db_session, make_user, make_model, make_file, make_print_job
    ):
        user = make_user(superuser=True)
        start, end = (
            datetime(2026, 8, 1, tzinfo=timezone.utc),
            datetime(2026, 9, 1, tzinfo=timezone.utc),
        )
        split = make_model("Split history")
        split_file = make_file(split)
        make_print_job(
            split_file,
            state=PrintJobState.COMPLETED,
            finished_at=datetime(2026, 7, 10, tzinfo=timezone.utc),
            actual_duration_s=300,
        )
        make_print_job(
            split_file,
            state=PrintJobState.FAILED,
            finished_at=start,
            actual_duration_s=300,
        )
        make_print_job(
            split_file,
            state=PrintJobState.COMPLETED,
            finished_at=start,
            actual_duration_s=20000,
        )
        same = make_model("Matching history")
        make_print_job(
            make_file(same),
            state=PrintJobState.COMPLETED,
            finished_at=start,
            actual_duration_s=300,
        )
        rows = models_listing.list_items(
            db_session,
            user,
            filters=ModelFilters(
                printed_after=start,
                printed_before=end,
                print_duration_max_s=10800,
                print_outcome=[PrintJobState.COMPLETED],
            ),
        )
        assert [row.id for row in rows] == [same.id]

    def test_uses_actual_duration_with_half_open_date_boundaries(
        self, db_session, make_user, make_model, make_file, make_print_job
    ):
        user = make_user(superuser=True)
        start, end = (
            datetime(2026, 8, 1, tzinfo=timezone.utc),
            datetime(2026, 9, 1, tzinfo=timezone.utc),
        )
        expected = None
        for name, finished, duration in [
            ("at start", start, 100),
            ("at end", end, 100),
            ("at max", start, 10800),
            ("unknown duration", start, None),
            ("under min", start, 99),
            ("unfinished", None, 100),
        ]:
            model = make_model(name)
            file = make_file(model, metadata={"estimated_time_s": 1})
            make_print_job(
                file,
                state=PrintJobState.COMPLETED,
                finished_at=finished,
                actual_duration_s=duration,
            )
            if name == "at start":
                expected = model.id
        rows = models_listing.list_items(
            db_session,
            user,
            filters=ModelFilters(
                printed_after=start,
                printed_before=end,
                print_duration_min_s=100,
                print_duration_max_s=10800,
            ),
        )
        assert [row.id for row in rows] == [expected]
