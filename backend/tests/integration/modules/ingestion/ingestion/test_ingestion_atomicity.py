"""``persist_artifact`` writes one artifact, or nothing at all.

It used to commit the File row before writing the thumbnail and the Metadata
row. A failure in between (a corrupt image, a full disk) left a committed File
with no metadata — a model that renders but has no print time, filament or cost,
and no error anywhere to explain it.

Thumbnails are no longer part of the commit at all: they are derivatives,
published later by their own job (``tests/integration/modules/media/
test_thumbnail_publication.py``). What remains here is that the commit is
bare, atomic, and hands the Artifact to the derivative source.
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Callable
from pathlib import Path

import pytest
from printstash_core.imports.contracts import CaptureManifestV2
from printstash_core.mesh.measurements import (
    VolumeLegacyUnassessed,
    VolumeMeasured,
    VolumeNotCalculated,
    VolumeNotCalculatedCause,
    VolumeUnavailable,
    VolumeUnavailableCause,
    encode_volume,
)
from sqlalchemy import Engine, event
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, SQLModel, create_engine, select

from app.core.cancellation import OperationCancelled
from app.core.config import _overlay
from app.core.errors import OperationError
from app.core.time import utcnow
from app.db.models import (
    File,
    FileType,
    JobKind,
    Metadata,
    Model,
    ModelProvenanceField,
    ModelProvenanceSource,
    ModelStar,
    PartGroup,
    PartOption,
    ProvenanceCapture,
    ReconcileCursor,
)
from app.db.session import (
    SQLiteSessionFactory,
    _set_sqlite_pragmas,
    get_session_factory,
)
from app.modules.ingestion import ingestion
from app.modules.library import provenance
from app.modules.storage.storage_backend.contracts import StorageConfigurationError
from app.modules.storage.storage_backend.local import LocalStorageBackend
from app.modules.storage.storage_backend.runtime import get_backend
from tests._statements import StatementLog
from tests.factories import (
    build_external_library,
    build_file,
    build_model,
    build_user,
)
from tests.factories.library_scale import build_library_at_scale
from tests.fakes.sqlite_work import sqlite_work


@pytest.fixture
def storage(tmp_path: Path):
    _overlay["storage_backend"] = "local"
    _overlay["data_dir"] = tmp_path / "files"
    _overlay["thumb_dir"] = tmp_path / "thumbs"
    for role, root in (("data", tmp_path / "files"), ("thumb", tmp_path / "thumbs")):
        root.mkdir()
        (root / ".printstash-storage-root.json").write_text(
            json.dumps({"format": 1, "installation": "a" * 64, "role": role}),
            encoding="utf-8",
        )
    yield get_backend()
    for key in ("storage_backend", "data_dir", "thumb_dir"):
        _overlay.pop(key, None)


@pytest.fixture
def model(db_session: Session) -> Model:
    model = build_model(db_session, name="Bracket", slug="bracket", hash="h" * 64)
    return model


def _staged(tmp_path: Path, name: str = "bracket.stl") -> Path:
    staged = tmp_path / name
    staged.write_bytes(b"solid bracket\nendsolid\n")
    return staged


def _persist(db_session: Session, model: Model, staged: Path, **kwargs):
    defaults = dict(
        model=model,
        staged_path=staged,
        original_filename=staged.name,
        file_type=FileType.STL,
        blob_hash=hashlib.sha256(staged.read_bytes()).hexdigest(),
        design=ingestion.SourceDesign(model.hash),
        meta={"estimated_time_s": 120},
    )
    defaults.update(kwargs)
    return ingestion.persist_artifact(db_session, ingestion.ArtifactCommand(**defaults))


def _visible_models(session: Session) -> list[Model]:
    """The Models a person can see, without the holder of external Artifacts."""
    return list(session.exec(select(Model).where(Model.name != "__external__")).all())


class TestPersistArtifact:
    def test_withdrawal_during_lookahead_prevents_external_writeback(
        self, db_session: Session, storage, model: Model, tmp_path: Path
    ) -> None:
        from app.core.cancellation import (
            OperationCancelled,
            cancellation_scope,
            checkpoint,
        )

        nas = tmp_path / "nas"
        nas.mkdir()
        library = build_external_library(db_session, nas, writeback_enabled=True)
        staged = _staged(tmp_path)
        original = staged.read_bytes()
        destination = nas / staged.name
        withdraw = threading.Event()
        writeback = ingestion.ExternalWriteback(str(destination), library.id)

        def reserve_next_member() -> None:
            checkpoint(force=True)
            withdraw.set()

        with cancellation_scope(withdraw.is_set), pytest.raises(OperationCancelled):
            _persist(
                db_session,
                model,
                staged,
                destination=writeback,
                on_reserved=reserve_next_member,
                blob_hash=hashlib.sha256(original).hexdigest(),
            )

        assert withdraw.is_set()
        assert not destination.exists()
        assert staged.read_bytes() == original
        files = select(File).where(File.model_id == model.id)
        assert db_session.exec(files).all() == []

        saved = _persist(
            db_session,
            model,
            staged,
            destination=writeback,
            blob_hash=hashlib.sha256(original).hexdigest(),
        )
        assert destination.read_bytes() == original
        assert db_session.exec(files).one().id == saved.id

    def test_external_writeback_rejects_replaced_root_then_retries_without_duplicate(
        self,
        db_session: Session,
        storage,
        model: Model,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        nas = tmp_path / "nas"
        nas.mkdir()
        library = build_external_library(db_session, nas, writeback_enabled=True)
        staged = _staged(tmp_path)
        original = staged.read_bytes()
        destination = nas / "bracket.stl"
        old_root = tmp_path / "old-nas"
        original_open = LocalStorageBackend._open_pinned_parent

        def replace_before_publication(adapter, path):
            nas.rename(old_root)
            nas.mkdir()
            return original_open(adapter, path)

        try:
            with monkeypatch.context() as patch:
                patch.setattr(
                    LocalStorageBackend,
                    "_open_pinned_parent",
                    replace_before_publication,
                )
                with pytest.raises(StorageConfigurationError):
                    _persist(
                        db_session,
                        model,
                        staged,
                        destination=ingestion.ExternalWriteback(
                            str(destination), library.id
                        ),
                        ingestion_key="issue-210-root-replacement",
                        blob_hash=hashlib.sha256(original).hexdigest(),
                    )
            assert not destination.exists()
            assert staged.read_bytes() == original
        finally:
            if nas.exists():
                nas.rmdir()
            if old_root.exists():
                old_root.rename(nas)

        saved = _persist(
            db_session,
            model,
            staged,
            destination=ingestion.ExternalWriteback(str(destination), library.id),
            ingestion_key="issue-210-root-replacement",
            blob_hash=hashlib.sha256(original).hexdigest(),
        )
        assert destination.read_bytes() == original
        assert saved.path == str(destination)
        assert (
            len(db_session.exec(select(File).where(File.model_id == model.id)).all())
            == 1
        )

    def test_persist_never_overwrites_an_unclaimed_destination(
        self, db_session: Session, storage, model: Model, tmp_path: Path
    ) -> None:
        occupied = Path(storage.blob_key(model.slug, 1, "bracket.stl"))
        occupied.parent.mkdir(parents=True, exist_ok=True)
        occupied.write_bytes(b"pre-existing user data")

        file_row = _persist(db_session, model, _staged(tmp_path))

        assert occupied.read_bytes() == b"pre-existing user data"
        assert file_row.path != str(occupied)
        assert Path(file_row.path).read_bytes() == b"solid bracket\nendsolid\n"

    def test_concurrent_same_hash_upload_dedups_instead_of_crashing(
        self, db_session: Session
    ) -> None:
        """Model.hash is UNIQUE. Two uploads of the same bytes race between the
        lookup and the insert; the loser must dedup onto the winner's model, not
        500 with an IntegrityError."""
        dedup_hash = "c" * 64

        def resolve_home() -> None:
            # Runs after resolve_or_create_model's SELECT found nothing and before
            # its INSERT lands — exactly the window the race lives in.
            with get_session_factory().session() as other:
                build_model(other, name="Winner", slug="winner", hash=dedup_hash)

        model, created = ingestion.resolve_or_create_model(
            db_session,
            dedup_hash=dedup_hash,
            model_name="Loser",
            collection=resolve_home,
        )

        assert created is False
        assert model.name == "Winner"
        assert (
            len(db_session.exec(select(Model).where(Model.hash == dedup_hash)).all())
            == 1
        )


class TestVerifyDurableArtifact:
    def test_confirms_the_published_artifact_in_one_read(
        self, db_session, storage, model, tmp_path
    ) -> None:
        artifact = _persist(db_session, model, _staged(tmp_path))
        model_id, file_id = model.id, artifact.id

        with StatementLog().recording() as log:
            ingestion.verify_durable_artifact(
                get_session_factory(), model_id=model_id, file_id=file_id
            )

        assert (log.count, log.max_bound_parameters) == (1, 2)
        assert Path(artifact.path).read_bytes() == b"solid bracket\nendsolid\n"

    def test_confirms_an_external_artifact_without_a_vault_copy(
        self, make_file, model, tmp_path
    ) -> None:
        source = tmp_path / "unmounted.stl"
        artifact = make_file(model, external=True, path=str(source), metadata={})

        ingestion.verify_durable_artifact(
            get_session_factory(), model_id=model.id, file_id=artifact.id
        )

        assert not source.exists()

    def test_refuses_a_file_belonging_to_another_model(
        self, make_model, make_file, model
    ) -> None:
        artifact = make_file(make_model(), external=True, metadata={})

        with pytest.raises(
            ingestion.ArtifactDurabilityError, match="artifact_rows_not_durable"
        ):
            ingestion.verify_durable_artifact(
                get_session_factory(), model_id=model.id, file_id=artifact.id
            )

    def test_refuses_a_file_without_its_own_metadata(self, make_file, model) -> None:
        make_file(model, metadata={})
        artifact = make_file(model, external=True)

        with pytest.raises(
            ingestion.ArtifactDurabilityError, match="artifact_rows_not_durable"
        ):
            ingestion.verify_durable_artifact(
                get_session_factory(), model_id=model.id, file_id=artifact.id
            )

    def test_refuses_a_missing_artifact(self, model) -> None:
        with pytest.raises(
            ingestion.ArtifactDurabilityError, match="artifact_rows_not_durable"
        ):
            ingestion.verify_durable_artifact(
                get_session_factory(), model_id=model.id, file_id=999
            )

    def test_refuses_a_missing_vault_blob(
        self, db_session, storage, model, tmp_path
    ) -> None:
        artifact = _persist(db_session, model, _staged(tmp_path))
        Path(artifact.path).unlink()

        with pytest.raises(
            ingestion.ArtifactDurabilityError, match="artifact_blob_not_durable"
        ):
            ingestion.verify_durable_artifact(
                get_session_factory(), model_id=model.id, file_id=artifact.id
            )


class TestIndexedInPlace:
    """A file indexed where it lies publishes nothing.

    Its version is reserved in the transaction that records its row, not in
    one of its own before a publication that never happens: a scan pays one
    write transaction per file instead of two, and a file that fails to
    record leaves no gap in its Model's versions.
    """

    def _indexed(self, db_session: Session, tmp_path: Path, staged: Path):
        library = build_external_library(db_session, tmp_path)
        return ingestion.ExternalIndexed(
            str(staged),
            library.id,
            source_key=staged.name,
            verified_at=utcnow(),
        )

    def test_a_failed_record_consumes_no_version(
        self,
        db_session: Session,
        storage,
        model: Model,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        staged = _staged(tmp_path)
        destination = self._indexed(db_session, tmp_path, staged)
        before = model.next_file_version

        def _boom(*_args, **_kwargs):
            raise RuntimeError("metadata boom")

        _boom.model_fields = ingestion.Metadata.model_fields
        monkeypatch.setattr(ingestion, "Metadata", _boom)
        with pytest.raises(RuntimeError, match="metadata boom"):
            _persist(db_session, model, staged, destination=destination)

        db_session.rollback()
        db_session.refresh(model)
        assert model.next_file_version == before

    def test_reserves_its_version_with_its_row(
        self, db_session: Session, storage, model: Model, tmp_path: Path
    ) -> None:
        staged = _staged(tmp_path)
        destination = self._indexed(db_session, tmp_path, staged)
        events: list[str] = []

        def statement(_conn, _cursor, sql, *_rest) -> None:
            if "next_file_version" in sql and sql.lstrip().upper().startswith("UPDATE"):
                events.append("reserve")
            elif sql.lstrip().upper().startswith("INSERT INTO FILES"):
                events.append("record")

        def commit(_conn) -> None:
            events.append("commit")

        event.listen(Engine, "before_cursor_execute", statement)
        event.listen(Engine, "commit", commit)
        try:
            _persist(db_session, model, staged, destination=destination)
        finally:
            event.remove(Engine, "before_cursor_execute", statement)
            event.remove(Engine, "commit", commit)

        reserved, recorded = events.index("reserve"), events.index("record")
        assert "commit" not in events[reserved:recorded]


class TestModelSlugs:
    """Slugs for libraries where thousands of files share a stem (#633).

    A miniature pack names a part "Base" in every folder. Each new Model
    probed one candidate slug per statement, so the nth "Base" cost n
    statements and a 16,000-file scan ran for hours.
    """

    def test_takes_the_first_free_suffix(self, db_session: Session) -> None:
        for slug in ("base", "base-2", "base-4"):
            build_model(db_session, name="Base", slug=slug)

        assert ingestion.unique_model_slug(db_session, "Base") == "base-3"

    @pytest.mark.parametrize(
        ("name", "expected"), [("Scale Model", "scale-model"), ("Base", "base-3")]
    )
    def test_slug_lookup_does_not_scan_unrelated_names(
        self, db_session, make_model, name, expected
    ) -> None:
        make_model(slug="base")
        make_model(slug="base-2")
        make_model(slug="base-4")
        build_library_at_scale(db_session, collections=8, models=1_000)

        with sqlite_work(db_session) as work:
            assert ingestion.unique_model_slug(db_session, name) == expected

        assert work.instructions < 1_000

    def test_a_trashed_model_still_reserves_its_slug(
        self, db_session, make_model
    ) -> None:
        make_model(slug="base", trashed=True)

        assert ingestion.unique_model_slug(db_session, "Base") == "base-2"

    def test_shortens_a_long_slug_again_at_the_first_two_digit_suffix(
        self, db_session, make_model
    ) -> None:
        name = "n" * 255
        digest = hashlib.sha256(name.encode()).hexdigest()[:8]
        make_model(slug=name)
        for number in range(2, 10):
            make_model(slug=f"{'n' * 244}-{digest}-{number}")

        with StatementLog().recording() as log:
            slug = ingestion.unique_model_slug(db_session, name)

        assert slug == f"{'n' * 243}-{digest}-10"
        assert log.count <= 2

    def test_ignores_a_longer_slug_that_shares_the_prefix(
        self, db_session: Session
    ) -> None:
        build_model(db_session, name="Base Plate", slug="base-plate")

        assert ingestion.unique_model_slug(db_session, "Base") == "base"

    def test_reads_the_taken_slugs_in_one_statement(self, db_session: Session) -> None:
        for index in range(1, 40):
            build_model(
                db_session, name="Base", slug="base" if index == 1 else f"base-{index}"
            )

        with StatementLog().recording() as log:
            slug = ingestion.unique_model_slug(db_session, "Base")

        assert (slug, log.count) == ("base-40", 1)

    def test_keeps_a_suffixed_long_slug_within_its_column(
        self, db_session: Session
    ) -> None:
        name = "n" * 255
        build_model(db_session, name=name, slug="n" * 255)

        assert len(ingestion.unique_model_slug(db_session, name)) == 255

    def test_refuses_a_model_name_longer_than_its_column(
        self, db_session: Session
    ) -> None:
        with pytest.raises(OperationError, match="model_name_too_long"):
            ingestion.resolve_or_create_model(
                db_session, dedup_hash="f" * 64, model_name="n" * 256
            )


class TestReserveNextVersion:
    def test_version_numbers_increment_across_revisions(
        self, db_session: Session, storage, model: Model, tmp_path: Path
    ) -> None:
        first = _persist(db_session, model, _staged(tmp_path, "v1.stl"))
        second = _persist(db_session, model, _staged(tmp_path, "v2.stl"))

        assert (first.version, second.version) == (1, 2)

    def test_concurrent_version_reservations_are_unique(self, tmp_path: Path) -> None:
        engine = create_engine(
            f"sqlite:///{tmp_path / 'versions.sqlite'}",
            connect_args={"check_same_thread": False},
        )
        event.listen(engine, "connect", _set_sqlite_pragmas)
        SQLModel.metadata.create_all(engine)
        with Session(engine) as session:
            concurrent_model = build_model(
                session, name="Concurrent", slug="concurrent", hash="c" * 64
            )
            model_id = concurrent_model.id
        assert model_id is not None

        start = threading.Barrier(3)
        versions: list[int] = []
        errors: list[BaseException] = []

        def reserve() -> None:
            try:
                with Session(engine) as session:
                    start.wait(timeout=5)
                    version = ingestion._reserve_next_version(session, model_id)
                    session.commit()
                    versions.append(version)
            except BaseException as exc:  # pragma: no cover - asserted below
                errors.append(exc)

        threads = [threading.Thread(target=reserve) for _ in range(2)]
        for thread in threads:
            thread.start()
        start.wait(timeout=5)
        for thread in threads:
            thread.join(timeout=10)

        try:
            assert errors == []
            assert sorted(versions) == [1, 2]
            with Session(engine) as session:
                assert session.get(Model, model_id).next_file_version == 3
        finally:
            engine.dispose()

    def test_concurrent_artifacts_get_distinct_versions_under_contention(
        self, tmp_path: Path, storage
    ) -> None:
        engine = create_engine(
            f"sqlite:///{tmp_path / 'artifacts.sqlite'}",
            connect_args={"check_same_thread": False},
        )
        event.listen(engine, "connect", _set_sqlite_pragmas)
        SQLModel.metadata.create_all(engine)
        with Session(engine) as session:
            concurrent_model = build_model(
                session, name="Race", slug="race", hash="a" * 64
            )
            model_id = concurrent_model.id
        assert model_id is not None

        staged: list[tuple[Path, bytes]] = []
        for index in range(2):
            content = f"G28 ; artifact {index}\n".encode()
            path = tmp_path / f"race-{index}.gcode"
            path.write_bytes(content)
            staged.append((path, content))

        start = threading.Barrier(3)
        errors: list[BaseException] = []
        session_factory = SQLiteSessionFactory(engine)

        def persist(path: Path, content: bytes) -> None:
            try:
                with Session(engine) as session:
                    model_row = session.get(Model, model_id)
                    assert model_row is not None
                    start.wait(timeout=5)
                    ingestion.persist_artifact(
                        session,
                        ingestion.ArtifactCommand(
                            model=model_row,
                            staged_path=path,
                            original_filename=path.name,
                            file_type=FileType.GCODE,
                            blob_hash=hashlib.sha256(content).hexdigest(),
                            design=ingestion.SourceDesign(model_row.hash),
                            meta={},
                        ),
                        session_factory=session_factory,
                    )
            except BaseException as exc:  # pragma: no cover - asserted below
                errors.append(exc)

        threads = [threading.Thread(target=persist, args=item) for item in staged]
        for thread in threads:
            thread.start()
        start.wait(timeout=5)
        for thread in threads:
            thread.join(timeout=15)

        try:
            assert errors == []
            with Session(engine) as session:
                rows = session.exec(
                    select(File).where(File.model_id == model_id).order_by(File.version)
                ).all()
            assert [row.version for row in rows] == [1, 2]
            assert sum(row.is_recommended for row in rows) == 1
            for row in rows:
                assert (
                    hashlib.sha256(Path(row.path).read_bytes()).hexdigest()
                    == row.sha256
                )
        finally:
            engine.dispose()


class TestIncomingDimensionEvidence:
    @pytest.mark.parametrize("axis", ["bbox_x_mm", "bbox_y_mm", "bbox_z_mm"])
    @pytest.mark.parametrize("value", [float("inf"), float("-inf"), -1.0, True])
    def test_rejects_nonphysical_incoming_dimensions_before_publication(
        self, db_session, storage, model, tmp_path, monkeypatch, axis, value
    ):
        calls = []
        original_publish = ingestion.prepare_file

        def observe_publication(*args, **kwargs):
            calls.append(kwargs)
            return original_publish(*args, **kwargs)

        monkeypatch.setattr(ingestion, "prepare_file", observe_publication)
        staged = _staged(tmp_path)
        with pytest.raises(ValueError):
            _persist(db_session, model, staged, meta={axis: value})
        assert calls == []
        assert staged.exists()
        assert (
            db_session.exec(select(File).where(File.model_id == model.id)).all() == []
        )


class TestIncomingVolumeEvidence:
    @pytest.mark.parametrize(
        "meta",
        [
            {"volume_state": "measured"},
            {"volume_method": "mesh_surface_integral"},
            {"volume_unavailable_cause": "not_watertight"},
            {"volume_not_calculated_cause": "enrichment_pending"},
            {"volume_measurement": {}},
            {"volume_mm3": True},
            {"volume_mm3": float("inf")},
            {"volume_mm3": 10**400},
            {
                "volume_measurement": encode_volume(VolumeMeasured(1.0)),
                "volume_mm3": 2.0,
            },
        ],
        ids=[
            "internal-state",
            "internal-method",
            "internal-unavailable",
            "internal-not-calculated",
            "missing-wire-fields",
            "bool-scalar",
            "infinite-scalar",
            "overflow-scalar",
            "scalar-disagreement",
        ],
    )
    def test_rejects_invalid_volume_before_artifact_side_effects(
        self, db_session, storage, model, tmp_path, monkeypatch, meta
    ):
        publication_calls = []
        original_publish = ingestion.prepare_file

        def observe_publication(*args, **kwargs):
            publication_calls.append(kwargs)
            return original_publish(*args, **kwargs)

        monkeypatch.setattr(ingestion, "prepare_file", observe_publication)
        staged = _staged(tmp_path)
        next_version = model.next_file_version
        with pytest.raises(ValueError):
            _persist(db_session, model, staged, meta=meta)
        db_session.expire_all()
        assert publication_calls == []
        assert model.next_file_version == next_version
        assert staged.exists()
        assert (
            db_session.exec(select(File).where(File.model_id == model.id)).all() == []
        )
        assert list(storage.walk_keys()) == []

    @pytest.mark.parametrize(
        "volume",
        [
            VolumeMeasured(1e-9),
            VolumeUnavailable(VolumeUnavailableCause.NOT_WATERTIGHT),
            VolumeNotCalculated(VolumeNotCalculatedCause.TOPOLOGY_NOT_EVALUATED),
        ],
    )
    def test_persists_explicit_volume_evidence(
        self, db_session, storage, model, tmp_path, volume
    ):
        from app.db.volume_metadata import read_volume

        artifact = _persist(
            db_session,
            model,
            _staged(tmp_path),
            meta={"volume_measurement": encode_volume(volume)},
        )
        metadata = db_session.exec(
            select(Metadata).where(Metadata.file_id == artifact.id)
        ).one()
        assert read_volume(metadata) == volume

    @pytest.mark.parametrize("value", [None, 0.0, -1.0, 1e-9, 500.0])
    def test_preserves_scalar_only_payload_as_unassessed(
        self, db_session, storage, model, tmp_path, value
    ):
        from app.db.volume_metadata import read_volume

        artifact = _persist(
            db_session, model, _staged(tmp_path), meta={"volume_mm3": value}
        )
        metadata = db_session.exec(
            select(Metadata).where(Metadata.file_id == artifact.id)
        ).one()
        assert read_volume(metadata) == VolumeLegacyUnassessed(value)
        assert metadata.volume_mm3 == value


class TestMetadata:
    def test_unknown_commit_resolution_keeps_the_published_blob(
        self,
        db_session: Session,
        storage,
        model: Model,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from app.db.models import OwnedStorageObject, StorageObjectState
        from app.modules.storage.storage_ownership import provider_ref_for_backend

        staged = _staged(tmp_path)
        original = staged.read_bytes()
        digest = hashlib.sha256(original).hexdigest()
        model_id = model.id
        ingestion_key = "bracket-lost-ack"
        distractor = storage.blob_key("other", 1, "unrelated.stl")
        storage.write_bytes(b"unrelated", distractor)
        published_keys: list[str] = []
        original_commit = db_session.commit
        commit_calls = 0

        def commit_then_lose_ack() -> None:
            nonlocal commit_calls
            commit_calls += 1
            original_commit()
            if commit_calls == 2:
                raise ConnectionError("acknowledgement lost after commit")

        def unavailable(*, key: str, **_kwargs) -> None:
            published_keys.append(key)
            raise OSError("database unavailable")

        with monkeypatch.context() as fault:
            fault.setattr(db_session, "commit", commit_then_lose_ack)
            fault.setattr(ingestion, "_resolve_committed_artifact", unavailable)
            with pytest.raises(ingestion.ArtifactCommitUncertain) as raised:
                _persist(db_session, model, staged, ingestion_key=ingestion_key)

        # An unresolved acknowledgement is not permission to roll back storage.
        db_session.rollback()
        assert isinstance(raised.value.__cause__, OSError)
        (key,) = published_keys
        namespace = storage.namespace_for(key)

        def committed_identity() -> tuple[int, str]:
            assert set(storage.walk_keys()) == {key, distractor}
            assert storage.read_bytes(key) == original
            assert storage.read_bytes(distractor) == b"unrelated"
            with get_session_factory().session() as fresh:
                artifact = fresh.exec(
                    select(File).where(File.model_id == model_id)
                ).one()
                assert artifact.id is not None
                assert artifact.model_id == model_id
                assert artifact.ingestion_key == ingestion_key
                assert artifact.path == key
                assert artifact.sha256 == digest
                metadata = fresh.exec(
                    select(Metadata).where(Metadata.file_id == artifact.id)
                ).one()
                assert metadata.file_id == artifact.id
                assert metadata.estimated_time_s == 120
                owner = fresh.exec(
                    select(OwnedStorageObject).where(
                        OwnedStorageObject.namespace == namespace
                    )
                ).one()
                assert owner.state == StorageObjectState.COMMITTED
                assert owner.key == key
                assert owner.backend == storage.backend_name
                assert owner.namespace == namespace
                assert owner.provider_ref == provider_ref_for_backend(
                    storage, namespace=namespace
                )
                assert owner.object_kind == "artifact"
                assert owner.sha256 == digest
                assert owner.size_bytes == len(original)
                return artifact.id, owner.publication_generation

        identity = committed_identity()
        retried = _persist(
            db_session, model, _staged(tmp_path), ingestion_key=ingestion_key
        )
        assert retried.id == identity[0]
        assert committed_identity() == identity

    def test_commit_ack_loss_resolves_from_a_fresh_session(
        self,
        db_session: Session,
        storage,
        model: Model,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A successful COMMIT followed by lost acknowledgement is terminal."""
        original_commit = db_session.commit
        commit_calls = 0

        def commit_then_lose_ack() -> None:
            nonlocal commit_calls
            commit_calls += 1
            original_commit()
            # The first commit closes the caller's read transaction. The
            # second is the File+Metadata ownership boundary.
            if commit_calls == 2:
                raise ConnectionError("acknowledgement lost after commit")

        monkeypatch.setattr(db_session, "commit", commit_then_lose_ack)
        file_row = _persist(db_session, model, _staged(tmp_path))

        assert file_row.id is not None
        with get_session_factory().session() as fresh:
            durable = fresh.get(File, file_row.id)
            assert durable is not None
            assert (
                fresh.exec(
                    select(Metadata).where(Metadata.file_id == file_row.id)
                ).first()
                is not None
            )
            assert durable.thumbnail_path is None
        assert Path(file_row.path).exists()
        assert not Path(storage.thumbnail_key(file_row.id)).exists()

    def test_persists_a_file_row_with_its_metadata_in_one_commit(
        self, db_session: Session, storage, model: Model, tmp_path: Path
    ) -> None:
        file_row = _persist(db_session, model, _staged(tmp_path))

        assert file_row.id is not None
        md = db_session.exec(
            select(Metadata).where(Metadata.file_id == file_row.id)
        ).first()
        assert md is not None and md.estimated_time_s == 120

    def test_rolls_back_precommit_bytes_on_cooperative_cancellation(
        self, db_session, storage, model, tmp_path, monkeypatch
    ):
        from app.core.cancellation import OperationCancelled

        cancellation = OperationCancelled()
        published = []
        metadata_file_ids = []
        original_publish = ingestion.prepare_file

        def observe_publication(*args, **kwargs):
            publication = original_publish(*args, **kwargs)
            receipt = publication.receipt
            published.append(receipt)
            assert Path(receipt.key).read_bytes() == b"solid bracket\nendsolid\n"
            return publication

        monkeypatch.setattr(ingestion, "prepare_file", observe_publication)

        def withdrawn_metadata(*_args, **kwargs):
            metadata_file_ids.append(kwargs["file_id"])
            raise cancellation

        withdrawn_metadata.model_fields = ingestion.Metadata.model_fields
        monkeypatch.setattr(ingestion, "Metadata", withdrawn_metadata)

        with pytest.raises(OperationCancelled) as raised:
            _persist(db_session, model, _staged(tmp_path))

        db_session.rollback()
        assert raised.value is cancellation
        assert (
            db_session.exec(select(File).where(File.model_id == model.id)).all() == []
        )
        assert len(metadata_file_ids) == 1
        assert (
            db_session.exec(
                select(Metadata).where(Metadata.file_id == metadata_file_ids[0])
            ).all()
            == []
        )
        assert len(published) == 1
        assert not Path(published[0].key).exists()

    def test_preserves_cancellation_when_receipt_cleanup_fails(
        self, db_session, storage, model, tmp_path, monkeypatch
    ):
        from app.core.cancellation import OperationCancelled

        cancellation = OperationCancelled()
        receipts = []

        def withdrawn_metadata(*_args, **_kwargs):
            raise cancellation

        def failed_cleanup(_backend, receipt):
            receipts.append(receipt)
            raise OSError("receipt cleanup unavailable")

        withdrawn_metadata.model_fields = ingestion.Metadata.model_fields
        monkeypatch.setattr(ingestion, "Metadata", withdrawn_metadata)
        monkeypatch.setattr(LocalStorageBackend, "rollback_create", failed_cleanup)

        with pytest.raises(OperationCancelled) as raised:
            _persist(db_session, model, _staged(tmp_path))

        assert raised.value is cancellation
        assert any("receipt cleanup" in note for note in cancellation.__notes__)
        assert (
            db_session.exec(select(File).where(File.model_id == model.id)).all() == []
        )
        assert len(receipts) == 1
        assert Path(receipts[0].key).read_bytes() == b"solid bracket\nendsolid\n"

    def test_preserves_cancellation_when_publication_retirement_is_unavailable(
        self, db_session, storage, model, tmp_path, monkeypatch
    ):
        from app.core.cancellation import OperationCancelled
        from app.db.models import OwnedStorageObject, StorageObjectState

        cancellation = OperationCancelled()

        def withdrawn_metadata(*_args, **_kwargs):
            raise cancellation

        def unavailable_retirement(*_args, **_kwargs):
            raise OperationalError(
                "retire publication", {}, OSError("database unavailable")
            )

        withdrawn_metadata.model_fields = ingestion.Metadata.model_fields
        monkeypatch.setattr(ingestion, "Metadata", withdrawn_metadata)
        monkeypatch.setattr(ingestion, "abandon_publication", unavailable_retirement)

        with pytest.raises(OperationCancelled) as raised:
            _persist(db_session, model, _staged(tmp_path))

        assert raised.value is cancellation
        assert any("receipt cleanup failed" in note for note in cancellation.__notes__)
        assert (
            db_session.exec(select(File).where(File.model_id == model.id)).all() == []
        )
        ownership = db_session.exec(select(OwnedStorageObject)).one()
        assert ownership.state == StorageObjectState.PENDING
        assert Path(ownership.key).read_bytes() == b"solid bracket\nendsolid\n"

    def test_preserves_committed_artifact_after_cooperative_cancellation(
        self, db_session, storage, model, tmp_path, monkeypatch
    ):
        from app.core.cancellation import OperationCancelled

        cancellation = OperationCancelled()
        original_commit = db_session.commit
        commit_calls = 0
        model_id = model.id
        staged = _staged(tmp_path)
        original_bytes = staged.read_bytes()

        def commit_then_cancel():
            nonlocal commit_calls
            commit_calls += 1
            original_commit()
            if commit_calls == 2:
                raise cancellation

        monkeypatch.setattr(db_session, "commit", commit_then_cancel)
        with pytest.raises(OperationCancelled) as raised:
            _persist(db_session, model, staged)

        assert raised.value is cancellation
        with get_session_factory().session() as fresh:
            durable = fresh.exec(select(File).where(File.model_id == model_id)).one()
            assert Path(durable.path).read_bytes() == original_bytes
            metadata = fresh.exec(
                select(Metadata).where(Metadata.file_id == durable.id)
            ).one()
            assert metadata.estimated_time_s == 120

    def test_failed_metadata_does_not_leave_orphan_file_row(
        self,
        db_session: Session,
        storage,
        model: Model,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A File row without its Metadata is the silent-corruption case."""

        def _boom(*_args, **_kwargs):
            raise RuntimeError("metadata boom")

        # ``Metadata`` is only ever called to construct the row; model_fields is read
        # first, so keep that attribute intact.
        _boom.model_fields = ingestion.Metadata.model_fields
        monkeypatch.setattr(ingestion, "Metadata", _boom)

        with pytest.raises(RuntimeError, match="metadata boom"):
            _persist(db_session, model, _staged(tmp_path))

        db_session.rollback()
        assert (
            db_session.exec(select(File).where(File.model_id == model.id)).all() == []
        )
        assert not Path(storage.blob_key(model.slug, 1, "bracket.stl")).exists()


class TestProvenance:
    def test_provenance_attachment_shares_artifact_transaction(
        self,
        db_session: Session,
        storage,
        model: Model,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A provenance failure must roll back the freshly-flushed Artifact too."""

        seen_file_ids: list[int] = []

        def _boom(session: Session, file_row: File, context: object) -> None:
            del session, context
            assert file_row.id is not None
            seen_file_ids.append(file_row.id)
            raise RuntimeError("provenance boom")

        monkeypatch.setattr(ingestion, "_attach_ingested_artifact", _boom)

        with pytest.raises(RuntimeError, match="provenance boom"):
            _persist(
                db_session,
                model,
                _staged(tmp_path),
                provenance_context=object(),
            )

        db_session.rollback()
        assert seen_file_ids
        assert (
            db_session.exec(select(File).where(File.model_id == model.id)).all() == []
        )

    def test_deduplicated_pipeline_recapture_refreshes_provenance_without_new_artifact(
        self, db_session: Session, storage, tmp_path: Path
    ) -> None:
        """A reusable blob still records a newer source snapshot before terminal dedupe."""
        staged = _staged(tmp_path)
        blob_hash = hashlib.sha256(staged.read_bytes()).hexdigest()
        actor = build_user(db_session, "capture-owner", superuser=True)
        model = build_model(db_session, name="Bracket", slug="bracket", hash=blob_hash)
        db_session.refresh(actor)
        db_session.refresh(model)
        assert model.id is not None
        file_row = build_file(
            db_session,
            model,
            path="provenance/existing.stl",
            filename=staged.name,
            file_type=FileType.STL,
            size_bytes=staged.stat().st_size,
            sha256=blob_hash,
        )

        def manifest(title: str, revision: str):
            return CaptureManifestV2.from_dict(
                {
                    "schema_version": 2,
                    "kind": "model_files",
                    "source": {
                        "provider": "printables",
                        "canonical_url": "https://printables.com/model/42",
                        "source_item_id": "42",
                        "source_revision": revision,
                        "adapter_version": "test",
                        "tags": [],
                        "fields": {"title": {"value": title, "origin": "confirmed"}},
                    },
                    "files": [
                        {
                            "id": "42:file",
                            "name": staged.name,
                            "file_type": "stl",
                            "size": staged.stat().st_size,
                        }
                    ],
                    "selected_ids": ["42:file"],
                }
            )

        first = provenance.ProvenanceContext(
            manifest=manifest("Original", "r1"),
            source_file_id="42:file",
            source_filename=staged.name,
            blob_sha256=blob_hash,
            actor_id=actor.id,
        )
        link = provenance.attach_ingested_artifact(db_session, file_row, first).link
        provenance.set_user_override(
            db_session,
            provenance_source_id=link.provenance_source_id,
            field_name="title",
            value="Local",
        )
        db_session.commit()
        engine = db_session.get_bind()
        assert isinstance(engine, Engine)
        ingestion.commit_staged_artifact(
            ingestion.StagedArtifact(
                staged_path=staged,
                original_filename=staged.name,
                model_name="Ignored",
                file_type=FileType.STL,
            ),
            ingestion_key="recapture",
            actor_user_id=actor.id,
            session_factory=SQLiteSessionFactory(engine),
            provenance_context=provenance.ProvenanceContext(
                manifest=manifest("Changed", "r2"),
                source_file_id="42:file",
                source_filename=staged.name,
                actor_id=actor.id,
            ),
        )
        assert db_session.exec(select(File).where(File.model_id == model.id)).all() == [
            file_row
        ]
        assert len(db_session.exec(select(ProvenanceCapture)).all()) == 2
        title = db_session.exec(
            select(ModelProvenanceField).where(
                ModelProvenanceField.provenance_source_id == link.provenance_source_id
            )
        ).one()
        assert provenance.effective_value(title) == "Local"


class TestCommitStagedArtifact:
    @staticmethod
    def _commit(staged: Path, **fields):
        stages: list[str] = []
        outcome = ingestion.commit_staged_artifact(
            ingestion.StagedArtifact(
                staged_path=staged,
                original_filename=staged.name,
                model_name="Bracket",
                file_type=FileType.STL,
                **fields,
            ),
            ingestion_key=f"commit-{staged.name}",
            report=lambda **reported: stages.append(reported["stage"]),
        )
        return outcome, stages

    def test_hashes_a_file_whose_digest_is_not_known(
        self, db_session: Session, storage, tmp_path: Path
    ) -> None:
        staged = _staged(tmp_path)
        expected = hashlib.sha256(staged.read_bytes()).hexdigest()

        outcome, stages = self._commit(staged)

        assert (db_session.get(File, outcome.file_id).sha256, stages[0]) == (
            expected,
            "hashing",
        )

    def test_uses_the_digest_the_bytes_were_received_with(
        self, db_session: Session, storage, tmp_path: Path
    ) -> None:
        # The digest is taken on the caller's proof, not recomputed: reading a
        # large upload a second time is the cost this avoids.
        staged = _staged(tmp_path)

        outcome, stages = self._commit(staged, received_sha256="c" * 64)

        assert (db_session.get(File, outcome.file_id).sha256, "hashing" in stages) == (
            "c" * 64,
            False,
        )

    @staticmethod
    def _fail_after(monkeypatch: pytest.MonkeyPatch, before=lambda: None) -> None:
        """Refuse the bytes once the Model exists, as a full or lost disk does."""

        def refuse(*_args, **_kwargs):
            before()
            raise OSError("no space left on device")

        monkeypatch.setattr(ingestion, "prepare_file", refuse)

    def test_a_failed_commit_leaves_no_model_without_files(
        self,
        db_session: Session,
        storage,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self._fail_after(monkeypatch)

        with pytest.raises(OSError, match="no space left"):
            self._commit(_staged(tmp_path), tags="kept, small")

        assert _visible_models(db_session) == []

    def test_a_cancelled_commit_leaves_no_model_without_files(
        self,
        db_session: Session,
        storage,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def cancel(*_args, **_kwargs):
            raise OperationCancelled()

        monkeypatch.setattr(ingestion, "prepare_file", cancel)

        with pytest.raises(OperationCancelled):
            self._commit(_staged(tmp_path))

        assert _visible_models(db_session) == []

    def test_a_retry_after_a_failed_commit_adds_one_model(
        self, db_session: Session, storage, tmp_path: Path
    ) -> None:
        staged = _staged(tmp_path)
        with pytest.MonkeyPatch.context() as broken:
            self._fail_after(broken)
            with pytest.raises(OSError, match="no space left"):
                self._commit(staged)

        outcome, _ = self._commit(staged)

        assert [model.id for model in _visible_models(db_session)] == [outcome.model_id]

    def test_a_failed_commit_keeps_the_model_it_was_added_to(
        self,
        db_session: Session,
        storage,
        make_model,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        staged = _staged(tmp_path)
        existing = make_model(hash=hashlib.sha256(staged.read_bytes()).hexdigest())
        self._fail_after(monkeypatch)

        with pytest.raises(OSError, match="no space left"):
            self._commit(staged)

        db_session.expire_all()
        assert db_session.get(Model, existing.id) is not None

    def test_a_failed_commit_keeps_a_model_another_upload_joined(
        self,
        db_session: Session,
        storage,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        staged = _staged(tmp_path)
        joined: list[tuple[int | None, bool]] = []

        def join() -> None:
            with get_session_factory().session() as other:
                model, created = ingestion.resolve_or_create_model(
                    other,
                    dedup_hash=hashlib.sha256(staged.read_bytes()).hexdigest(),
                    model_name="Bracket",
                )
                joined.append((model.id, created))

        self._fail_after(monkeypatch, join)

        with pytest.raises(OSError, match="no space left"):
            self._commit(staged)

        assert [(model.id, False) for model in _visible_models(db_session)] == joined

    @pytest.mark.parametrize(
        "use",
        [
            pytest.param(
                lambda session, model: ModelStar(
                    model_id=model.id, user_id=build_user(session).id
                ),
                id="starred",
            ),
            pytest.param(
                lambda _session, model: ModelProvenanceSource(
                    model_id=model.id,
                    provider="printables",
                    identity_key="1" * 64,
                    canonical_url="https://www.printables.com/model/1",
                ),
                id="sourced",
            ),
            pytest.param(
                lambda _session, model: PartGroup(
                    model_id=model.id, name="Lid", name_key="lid"
                ),
                id="given-part-choices",
            ),
        ],
    )
    def test_a_failed_commit_keeps_a_model_someone_used_meanwhile(
        self,
        db_session: Session,
        storage,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        use: Callable[[Session, Model], SQLModel],
    ) -> None:
        def join() -> None:
            with get_session_factory().session() as other:
                other.add(use(other, _visible_models(other)[0]))
                other.commit()

        self._fail_after(monkeypatch, join)

        with pytest.raises(OSError, match="no space left"):
            self._commit(_staged(tmp_path))

        assert len(_visible_models(db_session)) == 1

    def test_a_failed_commit_keeps_a_model_offered_as_a_part(
        self,
        db_session: Session,
        storage,
        make_model,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        owner = make_model()

        def offer() -> None:
            with get_session_factory().session() as other:
                model = next(m for m in _visible_models(other) if m.id != owner.id)
                group = PartGroup(model_id=owner.id, name="Lid", name_key="lid")
                other.add(group)
                other.flush()
                other.add(
                    PartOption(
                        part_group_id=group.id,
                        model_id=model.id,
                        name="Tall",
                        name_key="tall",
                    )
                )
                other.commit()

        self._fail_after(monkeypatch, offer)

        with pytest.raises(OSError, match="no space left"):
            self._commit(_staged(tmp_path))

        assert len(_visible_models(db_session)) == 2


class TestDerivativeHandoff:
    def test_commits_the_artifact_without_a_thumbnail(
        self, db_session: Session, storage, model: Model, tmp_path: Path
    ) -> None:
        file_row = _persist(db_session, model, _staged(tmp_path))

        assert file_row.thumbnail_path is None

    def test_nudges_the_derivative_source_after_the_commit(
        self, db_session: Session, storage, model: Model, tmp_path: Path
    ) -> None:
        _persist(db_session, model, _staged(tmp_path))

        cursor = db_session.get(ReconcileCursor, JobKind.DERIVATIVES_MESH)
        assert cursor is not None and cursor.nudged_at is not None

    def test_never_nudges_for_an_artifact_that_did_not_commit(
        self,
        db_session: Session,
        storage,
        model: Model,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def _boom(*_args, **_kwargs):
            raise RuntimeError("metadata boom")

        _boom.model_fields = ingestion.Metadata.model_fields
        monkeypatch.setattr(ingestion, "Metadata", _boom)

        with pytest.raises(RuntimeError, match="metadata boom"):
            _persist(db_session, model, _staged(tmp_path))

        db_session.rollback()
        assert db_session.get(ReconcileCursor, JobKind.DERIVATIVES_MESH) is None


class TestStagedAttemptPublication:
    def test_late_upload_completion_preserves_retried_staging(
        self, db_session, make_user, make_ingest_request, tmp_path, storage, monkeypatch
    ):
        from app.db.models import IngestRequestKind, Job, JobState, StagingLease
        from app.modules.ingestion import staging_leases
        from app.modules.work import service
        from tests.factories.ops import build_job_context

        owner = make_user()
        request = make_ingest_request(owner, kind=IngestRequestKind.UPLOAD)
        staged = tmp_path / "attempt.gcode"
        original = b"; original source\nG1 X1 Y1\n"
        replacement = b"; retry-owned bytes\nG1 X2 Y2\n"
        staged.write_bytes(original)
        staging_leases.create_job_lease(
            db_session,
            job_id=request.job_id,
            owner_user_id=owner.id,
            path=staged,
            size_bytes=len(original),
            sha256=hashlib.sha256(original).hexdigest(),
        )
        db_session.commit()
        context = build_job_context(request.job_id)
        monkeypatch.setattr(service, "nudge", lambda *_args, **_kwargs: None)
        retried_leases = []

        def retry_before_terminal(stage, job_id):
            if stage != "before_terminal":
                return
            service.cancel(job_id, actor=owner)
            staged.write_bytes(replacement)
            lease = staging_leases.create_job_lease(
                db_session,
                job_id=job_id,
                owner_user_id=owner.id,
                path=staged,
                size_bytes=len(replacement),
                sha256=hashlib.sha256(replacement).hexdigest(),
            )
            db_session.commit()
            retried_leases.append(lease.id)
            service.retry(job_id, actor=owner)

        monkeypatch.setattr(
            ingestion, "_fault_injection_checkpoint", retry_before_terminal
        )

        outcome = ingestion.ingest_staged_file(
            job_context=context,
            artifact=ingestion.StagedArtifact(
                staged_path=staged,
                original_filename="attempt.gcode",
                model_name="Attempt",
                file_type=FileType.GCODE,
            ),
            actor_user_id=owner.id,
        )

        assert outcome is not None
        db_session.expire_all()
        job = db_session.get(Job, request.job_id)
        assert job.state is JobState.QUEUED
        assert job.attempts == context.attempt
        assert job.execution_epoch != context.execution_epoch
        assert staged.read_bytes() == replacement
        assert db_session.get(StagingLease, retried_leases[0]) is not None
        assert (
            db_session.get(File, outcome.file_id).sha256
            == hashlib.sha256(original).hexdigest()
        )
