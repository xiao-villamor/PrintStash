"""Deciding whether a file on the printer is one of ours, without guessing.

A printer's storage contains files PrintStash uploaded and files the user put
there by SD card. Matching them back to library artifacts is what makes "already
on this printer" work — and a wrong match is worse than no match, because it
attributes somebody's print to the wrong model and then offers to delete the
wrong bytes.

So the matching is a strict ladder, and this file pins the order:

1. **Upload history** — we recorded sending this exact file. Strongest evidence.
2. **A vault marker** embedded in the G-code. Ours by construction.
3. **Filename**, weaker, because two models can produce `cube.gcode`. The plain
   `<stem>.gcode` of a stored `<stem>.gcode.3mf` counts only when one revision fits.
4. **Size**, last and weakest: any two files can happen to weigh the same.

The refusals matter as much as the ladder. A marker that is present but does not
match reports a *mismatch* rather than falling through to filename — falling
through would silently accept the weaker evidence exactly when the stronger
evidence says no. And an externally-started job is never treated as upload
history, since we did not send it and cannot claim what it printed.

A file that stops appearing is marked missing rather than deleted: the printer
may simply be offline, and forgetting the association would lose the link.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlmodel import Session, select

from app.db.models import File, Model, PrinterFile
from app.modules.printing import printer_files as pf
from app.modules.printing.printer_files import (
    build_traceable_remote_filename,
    sync_printer_files,
)
from app.modules.printing.revision_names import VaultMarker
from tests.factories import build_file, build_model, build_print_job, build_printer


class _FakeFile:
    """Minimal stand-in for File for pure filename/marker tests."""

    def __init__(self, id: int, original_filename: str, sha256: str) -> None:
        self.id = id
        self.original_filename = original_filename
        self.sha256 = sha256


class TestTraceableFilename:
    def test_long_sliced_names_keep_each_plate_distinct(self):
        file = _FakeFile(7, "a" * 512 + ".gcode.3mf", "deadbeef" * 8)
        names = [
            build_traceable_remote_filename(file, plate_index=index)
            for index in (2, 10)
        ]
        assert names[0] != names[1]
        assert all(len(name) <= 512 for name in names)
        assert "-plate-2__vault-f7-" in names[0]
        assert "-plate-10__vault-f7-" in names[1]
        assert all(name.endswith(".gcode") for name in names)

    def test_marker_round_trips_through_regex(self) -> None:
        f = _FakeFile(42, "My Cool Part.gcode", "abcdef0123456789" * 4)
        name = build_traceable_remote_filename(f)
        marker = VaultMarker.read(name)
        assert marker is not None
        assert marker.file_id == 42
        assert marker.names(f.sha256)

    def test_unsafe_characters_are_sanitised(self) -> None:
        f = _FakeFile(1, "../weird name!@#.gcode", "a" * 64)
        name = build_traceable_remote_filename(f)
        # Stem keeps only [A-Za-z0-9._-]; no path separators or specials survive.
        assert "/" not in name and "!" not in name and "@" not in name
        assert VaultMarker.read(name) is not None

    def test_empty_stem_falls_back_to_print(self) -> None:
        f = _FakeFile(7, "....gcode", "deadbeef" * 8)
        assert build_traceable_remote_filename(f).startswith("print__vault-f7-")

    @pytest.mark.parametrize("suffix", [".gcode", ".bgcode", ".g", ".gco", "...BGCODE"])
    def test_extension_only_filename_uses_print_display_name(self, suffix: str) -> None:
        f = _FakeFile(7, suffix, "deadbeef" * 8)
        extension = "." + suffix.lstrip(".")
        assert build_traceable_remote_filename(f) == (
            f"print__vault-f7-deadbeefdead{extension}"
        )

    @pytest.mark.parametrize("stem", ["gcode", "bgcode", "g", "gco"])
    def test_extension_word_retains_its_display_name(self, stem: str) -> None:
        f = _FakeFile(7, stem, "deadbeef" * 8)
        assert build_traceable_remote_filename(f) == (
            f"{stem}__vault-f7-deadbeefdead.gcode"
        )

    @pytest.mark.parametrize("stem", ["gcode", "bgcode"])
    def test_dotted_stem_retains_its_display_name(self, stem: str) -> None:
        f = _FakeFile(7, f".{stem}.{stem}", "deadbeef" * 8)
        assert build_traceable_remote_filename(f) == (
            f"{stem}__vault-f7-deadbeefdead.{stem}"
        )

    def test_empty_filename_uses_print_display_name(self) -> None:
        f = _FakeFile(7, "", "deadbeef" * 8)
        assert (
            build_traceable_remote_filename(f) == "print__vault-f7-deadbeefdead.gcode"
        )

    def test_non_gcode_suffix_is_coerced(self) -> None:
        f = _FakeFile(9, "model.stl", "cafe" * 16)
        assert build_traceable_remote_filename(f).endswith(".gcode")

    def test_long_stem_is_truncated_within_limit(self) -> None:
        f = _FakeFile(123, "x" * 1000 + ".gcode", "b" * 64)
        name = build_traceable_remote_filename(f)
        assert len(name) <= 512
        assert VaultMarker.read(name) is not None

    def test_trailing_marker_wins_over_decoy_in_stem(self) -> None:
        # A user-chosen stem that itself looks like a marker must not be matched
        # ahead of the genuine trailing marker.
        spoof = "vault-f99-deadbeef12__vault-f42-abcdef012345.gcode"
        marker = VaultMarker.read(spoof)
        assert marker is not None
        assert marker.file_id == 42

    def test_bare_lookalike_without_delimiter_is_not_a_marker(self) -> None:
        # No "__" delimiter => not a vault-generated marker (e.g. an external
        # file a user happened to name this way).
        assert VaultMarker.read("vault-f99-deadbeef12.gcode") is None

    def test_build_from_lookalike_stem_still_matches_real_id(self) -> None:
        f = _FakeFile(7, "vault-f99-deadbeef12.gcode", "cafe" * 16)
        marker = VaultMarker.read(build_traceable_remote_filename(f))
        assert marker is not None and marker.file_id == 7


class TestRemoteFieldParsers:
    def test_remote_name_prefers_the_path_with_no_leading_slash(self) -> None:
        assert pf._remote_name({"path": "/sub/a.gcode"}) == "sub/a.gcode"
        assert pf._remote_name({"filename": "b.gcode"}) == "b.gcode"
        assert pf._remote_name({"name": "  c.gcode  "}) == "  c.gcode  "
        assert pf._remote_name({}) is None

    def test_remote_size_coerces_whatever_the_printer_reported(self) -> None:
        assert pf._remote_size({"size": "456"}) == 456
        assert pf._remote_size({"size": 0}) == 0
        assert pf._remote_size({"size_bytes": 789}) == 789
        assert pf._remote_size({"size": "not-a-number"}) is None
        assert pf._remote_size({}) is None

    def test_remote_modified_is_utc_aware(self) -> None:
        # Regression: a UTC Unix timestamp must come back as aware UTC, not a
        # server-local naive datetime.
        got = pf._remote_modified({"modified": 1700000000})
        assert got == datetime(2023, 11, 14, 22, 13, 20, tzinfo=timezone.utc)
        assert got.tzinfo is not None

    def test_remote_modified_is_none_for_an_unusable_timestamp(self) -> None:
        assert pf._remote_modified({}) is None
        assert pf._remote_modified({"modified": "bad"}) is None


def _make_gcode(
    session: Session,
    *,
    name: str = "part.gcode",
    size: int = 123,
    model_slug: str = "part",
) -> tuple[Model, File]:
    model = build_model(
        session, name=model_slug.title(), slug=model_slug, hash=model_slug[0] * 64
    )
    f = build_file(
        session,
        model,
        path=f"/data/{name}",
        filename=name,
        file_type="gcode",
        version=1,
        size_bytes=size,
        sha256="f" * 64,
    )
    return model, f


class TestSyncPrinterFiles:
    @pytest.mark.parametrize(
        "invalid",
        [
            pytest.param({"filename": "/valid-0.gcode", "size": 0}, id="conflict"),
            pytest.param({"name": " "}, id="blank"),
            pytest.param({"filename": 4}, id="wrong-type"),
            pytest.param({"path": "bad", "size": -1}, id="negative"),
            pytest.param({"path": "bad", "size": 0.5}, id="fraction"),
            pytest.param({"path": "bad", "size": True}, id="boolean"),
            pytest.param({"path": "bad", "size": "unknown"}, id="bad-size"),
            pytest.param({"path": "bad", "hash": "x" * 65}, id="long-digest"),
        ],
    )
    def test_refuses_partial_inventory_before_writing(
        self, db_session, make_printer, sql_statements, invalid
    ):
        from printstash_core.printers import ProviderError

        printer_id = make_printer().id
        files = [{"path": f"valid-{i}.gcode"} for i in range(513)]
        with sql_statements.recording(), pytest.raises(ProviderError) as failure:
            sync_printer_files(
                db_session, printer_id=printer_id, remote_files=[*files, invalid]
            )

        assert failure.value.code == "provider_invalid_response"
        assert sql_statements.count == 0

    def test_sync_keeps_one_file_per_normalized_path(self, db_session, make_printer):
        rows = sync_printer_files(
            db_session,
            printer_id=make_printer().id,
            remote_files=[
                {"path": "a/part.gcode", "size": 10, "sha256": "abc", "modified": 100},
                {
                    "filename": "/a/part.gcode",
                    "size_bytes": "10",
                    "hash": "abc",
                    "modified_at": "100",
                },
                {"name": "b/part.gcode", "size": 20},
            ],
        )

        assert [(row.remote_filename, row.size_bytes, row.sha256) for row in rows] == [
            ("a/part.gcode", 10, "abc"),
            ("b/part.gcode", 20, None),
        ]

    def test_inventory_audit_trail_scales_by_refresh(
        self, db_session, make_printer, make_user, sql_statements
    ):
        import json

        from app.db.models import AuditLog
        from app.modules.administration import audit

        audit.install_audit_listeners()
        actor = make_user().id
        counts = []
        previous_actor = audit.current_audit_context()
        try:
            audit.set_audit_context(actor_id=actor, ip="127.0.0.1")
            for size in (4, 64):
                printer = make_printer()
                rows = [{"path": f"test-{n}.gcode", "size": 20} for n in range(size)]
                per_size = []
                for action, value in (("create", 20), ("update", 35)):
                    for row in rows:
                        row["size"] = value
                    with sql_statements.recording():
                        saved = sync_printer_files(
                            db_session, printer_id=printer.id, remote_files=rows
                        )
                    ids = {r.id for r in saved}
                    entries = db_session.exec(
                        select(AuditLog).where(
                            AuditLog.resource_type == "printer_files",
                            AuditLog.action == action,
                        )
                    ).all()
                    entries = [r for r in entries if r.resource_id in ids]
                    assert {r.resource_id for r in entries} == ids
                    assert all(
                        r.actor_id == actor
                        and r.ip == "127.0.0.1"
                        and json.loads(r.diff_json)["size_bytes"]["after"] == value
                        for r in entries
                    )
                    per_size.append(sql_statements.count)
                counts.append(per_size)
        finally:
            audit.set_audit_context(actor_id=previous_actor[0], ip=previous_actor[1])
        assert counts[0] == counts[1], counts

    def test_failed_inventory_refresh_can_be_retried(self, db_session, make_printer):
        from sqlalchemy import event

        printer_id = make_printer().id
        initial = [{"path": "old.gcode", "size": 20}]
        sync_printer_files(db_session, printer_id=printer_id, remote_files=initial)
        # Flush existing changes before the simulated failure in inserting new rows.
        updated = [{"path": "old.gcode", "size": 30}, {"path": "new.gcode"}]

        def fail_insert(conn, cursor, statement, params, context, many):
            if statement.lower().startswith("insert into printer_files"):
                raise RuntimeError("interrupted inventory refresh")

        engine = db_session.get_bind()
        event.listen(engine, "before_cursor_execute", fail_insert)
        try:
            with pytest.raises(RuntimeError, match="interrupted inventory"):
                sync_printer_files(
                    db_session, printer_id=printer_id, remote_files=updated
                )
        finally:
            event.remove(engine, "before_cursor_execute", fail_insert)
            db_session.rollback()
        assert [
            (r.remote_filename, r.size_bytes)
            for r in pf.list_printer_files(db_session, printer_id=printer_id)
        ] == [("old.gcode", 20)]
        rows = sync_printer_files(
            db_session, printer_id=printer_id, remote_files=updated
        )
        assert [(r.remote_filename, r.size_bytes) for r in rows] == [
            ("new.gcode", None),
            ("old.gcode", 30),
        ]

    def test_inventory_refresh_scales_by_report_batch(
        self,
        db_session,
        make_model,
        make_file,
        make_printer,
        make_print_job,
        sql_statements,
    ):
        printer = make_printer()
        model = make_model("Machine fixtures")
        known = make_file(
            model, filename="known.gcode", file_type="gcode", size_bytes=1234
        )
        make_print_job(
            known, printer_id=printer.id, remote_filename="sent.gcode", source="vault"
        )
        counts = []
        for size in (8, 64, 260):
            reported = [
                {"path": f"machine-{i}.gcode", "size": 1234 if i % 4 == 2 else 20 + i}
                for i in range(size)
            ]
            reported.extend(
                [
                    {"path": "sub/known.gcode"},
                    {"path": "by-size.gcode", "size": 1234},
                    {"path": "sent.gcode"},
                    {"path": build_traceable_remote_filename(known)},
                ]
            )
            counts_at_size = []
            for _ in range(2):
                with sql_statements.recording():
                    rows = sync_printer_files(
                        db_session, printer_id=printer.id, remote_files=reported
                    )
                assert [r.remote_filename for r in rows] == sorted(
                    r["path"] for r in reported
                )
                assert {r.matched_by for r in rows if r.file_id == known.id} == {
                    "vault_marker",
                    "upload_history",
                    "filename",
                    "size",
                }
                assert sum(r.matched_by == "external" for r in rows) == size - size // 4
                counts_at_size.append(sql_statements.count)
            counts.append(counts_at_size)
        # The expanded inventory also updates old rows and, when auditing is
        # installed, records those updates as a second write batch.
        assert counts[1][0] <= counts[0][0] + 2 and counts[1][1] <= counts[0][1], counts
        # The last inventory crosses the 256-item match batch; each extra batch
        # can read marker IDs, upload history, filenames and sizes once.
        assert counts[2][0] <= counts[1][0] + 5 and counts[2][1] <= counts[1][1] + 5, (
            counts
        )

    @pytest.mark.parametrize("custom_name", [False, True])
    def test_sync_preserves_selected_plate(self, db_session: Session, custom_name):
        _, file = _make_gcode(db_session, name="part.gcode.3mf")
        printer = build_printer(db_session)
        remote = (
            "custom.gcode"
            if custom_name
            else build_traceable_remote_filename(file, plate_index=10)
        )
        build_print_job(
            db_session,
            file,
            printer_id=printer.id,
            remote_filename=remote,
            plate_index=10,
        )
        pf.upsert_printer_file(
            db_session,
            printer_id=printer.id,
            remote_filename=remote,
            file_id=file.id,
            matched_by="upload_history",
            plate_index=10,
        )
        rows = sync_printer_files(
            db_session,
            printer_id=printer.id,
            remote_files=[{"path": remote, "size": 999}],
        )
        assert rows[0].file_id == file.id
        assert rows[0].plate_index == 10

    @pytest.mark.parametrize("reappears", [False, True])
    def test_replaced_cached_project_loses_its_saved_plate(
        self, db_session: Session, reappears
    ):
        _, revision = _make_gcode(db_session, name="bracket.gcode.3mf")
        printer = build_printer(db_session)
        remote = build_traceable_remote_filename(
            revision, plate_index=2, native_project=True
        )
        pf.upsert_printer_file(
            db_session,
            printer_id=printer.id,
            remote_filename=remote,
            file_id=revision.id,
            size_bytes=400,
            plate_index=2,
            matched_by="upload_history",
        )
        if reappears:
            sync_printer_files(db_session, printer_id=printer.id, remote_files=[])
        rows = sync_printer_files(
            db_session,
            printer_id=printer.id,
            remote_files=[{"path": remote, "size": 400 if reappears else 399}],
        )
        assert rows[0].file_id == revision.id
        assert rows[0].plate_index is None

    def test_replacing_sliced_upload_clears_selected_plate(self, db_session: Session):
        _, sliced = _make_gcode(db_session, name="part.gcode.3mf")
        _, plain = _make_gcode(db_session, model_slug="other")
        printer = build_printer(db_session)
        for file, plate in ((sliced, 10), (plain, None)):
            pf.upsert_printer_file(
                db_session,
                printer_id=printer.id,
                remote_filename="custom.gcode",
                file_id=file.id,
                matched_by="upload_history",
                plate_index=plate,
            )
        stored = db_session.exec(select(PrinterFile)).one()
        assert stored.file_id == plain.id
        assert stored.plate_index is None

    def test_sync_clears_plate_when_marker_no_longer_matches(self, db_session: Session):
        _, file = _make_gcode(db_session, name="part.gcode.3mf")
        printer = build_printer(db_session)
        remote = build_traceable_remote_filename(file, plate_index=10)
        pf.upsert_printer_file(
            db_session,
            printer_id=printer.id,
            remote_filename=remote,
            file_id=file.id,
            matched_by="upload_history",
            plate_index=10,
        )
        file.deleted_at = datetime.now(timezone.utc)
        db_session.add(file)
        db_session.commit()
        rows = sync_printer_files(
            db_session,
            printer_id=printer.id,
            remote_files=[{"path": remote, "size": 999}],
        )
        assert rows[0].file_id is None
        assert rows[0].plate_index is None

    def test_sync_matches_upload_history_first(self, db_session: Session):
        _, f = _make_gcode(db_session)
        printer = build_printer(
            db_session, name="Ender", moonraker_url="http://10.0.0.1:7125"
        )
        build_print_job(
            db_session,
            f,
            printer_id=printer.id,
            remote_filename="folder/custom-name.gcode",
        )

        rows = sync_printer_files(
            db_session,
            printer_id=printer.id,
            remote_files=[{"path": "folder/custom-name.gcode", "size": 999}],
        )

        assert len(rows) == 1
        assert rows[0].file_id == f.id
        assert rows[0].matched_by == "upload_history"

    def test_sync_matches_vault_marker_before_filename(self, db_session: Session):
        _, marked = _make_gcode(
            db_session,
            name="same-name.gcode",
            size=111,
            model_slug="marked",
        )
        _, newer_same_name = _make_gcode(
            db_session,
            name="same-name.gcode",
            size=222,
            model_slug="newer",
        )
        printer = build_printer(
            db_session, name="Ender", moonraker_url="http://10.0.0.1:7125"
        )

        remote_filename = build_traceable_remote_filename(marked)
        rows = sync_printer_files(
            db_session,
            printer_id=printer.id,
            remote_files=[
                {
                    "path": f"subdir/{remote_filename}",
                    "size": newer_same_name.size_bytes,
                }
            ],
        )

        assert rows[0].file_id == marked.id
        assert rows[0].matched_by == "vault_marker"

    def test_refuses_a_marker_outside_the_database_range(
        self, db_session, make_printer
    ):
        printer = make_printer()
        _, known = _make_gcode(db_session)
        name = f"part__vault-f{2**75}-{known.sha256[:12]}.gcode"
        rows = sync_printer_files(
            db_session,
            printer_id=printer.id,
            remote_files=[{"path": name, "size": known.size_bytes}],
        )

        assert rows[0].file_id is None
        assert rows[0].matched_by == "vault_marker_mismatch"
        assert pf.confirmed_revision_id(db_session, rows[0]) is None

    def test_sync_reports_marker_mismatch_without_guessing(self, db_session: Session):
        _, f = _make_gcode(db_session)
        printer = build_printer(
            db_session, name="Ender", moonraker_url="http://10.0.0.1:7125"
        )

        rows = sync_printer_files(
            db_session,
            printer_id=printer.id,
            remote_files=[
                {
                    "path": f"part__vault-f{f.id}-{'0' * 12}.gcode",
                    "size": f.size_bytes,
                }
            ],
        )

        assert rows[0].file_id is None
        assert rows[0].matched_by == "vault_marker_mismatch"

    def test_sync_does_not_match_external_job_as_upload_history(
        self, db_session: Session
    ):
        _, f = _make_gcode(db_session)
        printer = build_printer(
            db_session, name="Ender", moonraker_url="http://10.0.0.1:7125"
        )
        build_print_job(
            db_session,
            f,
            printer_id=printer.id,
            remote_filename="external-name.gcode",
            source="external",
        )

        rows = sync_printer_files(
            db_session,
            printer_id=printer.id,
            remote_files=[{"path": "external-name.gcode", "size": 999}],
        )

        assert rows[0].file_id is None
        assert rows[0].matched_by == "external"

    def test_sync_matches_filename_then_marks_missing(self, db_session: Session):
        _, f = _make_gcode(db_session, name="bracket.gcode", size=456)
        printer = build_printer(
            db_session, name="Ender", moonraker_url="http://10.0.0.1:7125"
        )

        rows = sync_printer_files(
            db_session,
            printer_id=printer.id,
            remote_files=[{"path": "subdir/bracket.gcode", "size": 456}],
        )
        assert rows[0].file_id == f.id
        assert rows[0].matched_by == "filename"
        assert rows[0].missing_since is None

        rows = sync_printer_files(db_session, printer_id=printer.id, remote_files=[])
        assert rows[0].missing_since is not None
        assert pf.list_printer_files(db_session, printer_id=printer.id) == []

    @pytest.mark.parametrize(
        ("stored", "remote", "matched_by"),
        [
            ("Part.gcode.3mf", "Part.gcode", "sliced_archive"),
            ("Part.gcode.3mf", "sub/part.GCODE", "sliced_archive"),
            ("Ñandú.gcode.3mf", "Ñandú.gcode", "sliced_archive"),
            ("Part.gcode", "PART.gcode", "filename"),
        ],
    )
    def test_matches_a_name_that_differs_from_the_stored_one(
        self, db_session, make_printer, stored, remote, matched_by
    ):
        _, revision = _make_gcode(db_session, name=stored)
        rows = sync_printer_files(
            db_session,
            printer_id=make_printer().id,
            remote_files=[{"path": remote, "size": 999}],
        )

        assert [(row.file_id, row.matched_by) for row in rows] == [
            (revision.id, matched_by)
        ]
        assert pf.confirmed_revision_id(db_session, rows[0]) is None

    def test_prefers_the_name_as_written_to_a_newer_one_in_another_case(
        self, db_session, make_printer
    ):
        _, exact = _make_gcode(db_session, name="part.gcode")
        _make_gcode(db_session, name="PART.gcode", model_slug="other")
        [row] = sync_printer_files(
            db_session,
            printer_id=make_printer().id,
            remote_files=[{"path": "part.gcode"}],
        )

        assert row.file_id == exact.id

    def test_prefers_the_archive_to_a_file_of_the_same_size(
        self, db_session, make_printer
    ):
        _, archive = _make_gcode(db_session, name="part.gcode.3mf")
        _make_gcode(db_session, name="unrelated.gcode", size=999, model_slug="other")
        [row] = sync_printer_files(
            db_session,
            printer_id=make_printer().id,
            remote_files=[{"path": "part.gcode", "size": 999}],
        )

        assert (row.file_id, row.matched_by) == (archive.id, "sliced_archive")

    def test_refuses_to_choose_between_archives(self, db_session, make_printer):
        _make_gcode(db_session, name="part.gcode.3mf")
        _make_gcode(db_session, name="PART.gcode.3mf", model_slug="other")
        [row] = sync_printer_files(
            db_session,
            printer_id=make_printer().id,
            remote_files=[{"path": "part.gcode", "size": 999}],
        )

        assert (row.file_id, row.matched_by) == (None, "external")

    def test_ignores_an_archive_in_the_trash(self, db_session, make_printer):
        _, archive = _make_gcode(db_session, name="part.gcode.3mf")
        archive.deleted_at = datetime.now(timezone.utc)
        db_session.commit()
        [row] = sync_printer_files(
            db_session,
            printer_id=make_printer().id,
            remote_files=[{"path": "part.gcode", "size": 999}],
        )

        assert row.file_id is None

    def test_reads_report_mappings_in_filename_order(self, db_session, make_printer):
        from types import MappingProxyType

        printer = make_printer()
        names = ["last.gcode", "first.gcode"]
        rows = sync_printer_files(
            db_session,
            printer_id=printer.id,
            remote_files=tuple(MappingProxyType({"path": name}) for name in names),
        )

        assert [row.remote_filename for row in rows] == sorted(names)
        assert pf.list_printer_files(db_session, printer_id=printer.id) == rows

    def test_sync_keeps_unmatched_external_file(self, db_session: Session):
        printer = build_printer(
            db_session, name="Ender", moonraker_url="http://10.0.0.1:7125"
        )

        sync_printer_files(
            db_session,
            printer_id=printer.id,
            remote_files=[{"path": "external.gcode", "size": 789}],
        )

        row = db_session.exec(select(PrinterFile)).one()
        assert row.file_id is None
        assert row.matched_by == "external"
