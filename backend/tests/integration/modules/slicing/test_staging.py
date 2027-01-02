"""Extra models are bounded private staging receipts and never library Artifacts."""

import hashlib
import io
from datetime import timedelta

import pytest
from sqlalchemy import event
from sqlmodel import select

from app.core.config import _overlay
from app.core.errors import OperationError
from app.core.time import ensure_utc, utcnow
from app.db.models import StagingLease
from app.db.session import get_session_factory
from app.modules.ingestion import staging_cleanup
from app.modules.slicing import staging
from app.modules.storage import storage
from tests.factories.content import ascii_stl
from tests.factories.meshes import box_stl

BOX = box_stl(10, 12, 14)


class TestStage:
    @pytest.mark.parametrize("data", [BOX, ascii_stl()], ids=["binary", "ascii"])
    def test_retains_an_owned_bounded_stl(self, db_session, make_user, data):
        actor = make_user()

        receipt = staging.stage(actor, "extra.STL", io.BytesIO(data))

        path = staging.resolve(actor, receipt)
        assert path.read_bytes() == data
        assert receipt.size_bytes == len(data)
        assert receipt.sha256 == hashlib.sha256(data).hexdigest()
        assert db_session.get(StagingLease, receipt.token).owner_user_id == actor.id

    def test_forgets_expired_uploads_without_deleting_replacements(
        self, db_session, make_user
    ):
        actor = make_user()
        first = staging.stage(actor, "keep.stl", io.BytesIO(BOX))
        second = staging.stage(actor, "drop.stl", io.BytesIO(BOX))
        replacement = staging.resolve(actor, first)
        original = staging.resolve(actor, second)
        replacement.unlink()
        replacement.write_bytes(b"belongs to someone else")
        db_session.get(StagingLease, first.token).expires_at = utcnow() - timedelta(
            seconds=1
        )
        db_session.get(StagingLease, second.token).expires_at = utcnow() - timedelta(
            seconds=1
        )
        db_session.commit()

        with pytest.raises(OperationError, match="slicing_expired"):
            staging.resolve(actor, second)
        staging_cleanup.prune_expired(db_session)
        db_session.commit()

        assert replacement.read_bytes() == b"belongs to someone else"
        assert not original.exists()
        assert db_session.get(StagingLease, second.token) is None
        assert db_session.get(StagingLease, first.token) is not None

    def test_stream_can_close_without_reading(self, make_user):
        actor = make_user()
        receipt = staging.stage(actor, "part.stl", io.BytesIO(BOX))
        chunks, _ = staging.open_source(actor, receipt)

        chunks.close()

        assert not list(chunks)

    @pytest.mark.usefixtures("threaded_hub_db")
    def test_expiry_respects_a_concurrently_extended_receipt(
        self, db_session, make_user
    ):
        actor = make_user()
        receipt = staging.stage(actor, "part.stl", io.BytesIO(BOX))
        now = utcnow()
        deadline = now + timedelta(hours=24)

        def extend(_session, _receipt):
            with get_session_factory().scoped_session() as worker:
                staging.retain_sources(worker, actor, (receipt,), deadline)
                worker.commit()

        event.listen(db_session, "loaded_as_persistent", extend, once=True)

        removed = staging_cleanup.prune_expired(
            db_session, now=now + timedelta(hours=2)
        )
        db_session.commit()

        assert removed == (0, 0)
        assert (
            ensure_utc(db_session.get_one(StagingLease, receipt.token).expires_at)
            == deadline
        )
        assert staging.resolve(actor, receipt).read_bytes() == BOX

    def test_retention_never_shortens_another_previews_lease(
        self, db_session, make_user
    ):
        actor = make_user()
        receipt = staging.stage(actor, "part.stl", io.BytesIO(BOX))
        deadline = utcnow() + timedelta(hours=24)
        staging.retain_sources(db_session, actor, (receipt,), deadline)
        db_session.commit()

        staging.retain_sources(
            db_session, actor, (receipt,), deadline - timedelta(hours=1)
        )
        db_session.commit()

        assert (
            ensure_utc(db_session.get_one(StagingLease, receipt.token).expires_at)
            == deadline
        )

    @pytest.mark.parametrize(
        ("filename", "data"),
        [
            ("../part.stl", BOX),
            ("folder\\part.stl", BOX),
            ("bad\n.stl", BOX),
            ("bad\ud800.stl", BOX),
            ("x" * 300 + ".stl", BOX),
            ("part.step", BOX),
            ("part.stl", BOX[:-1]),
            ("part.stl", b"solid broken"),
            ("part.stl", b""),
        ],
        ids=[
            "path",
            "windows",
            "control",
            "unicode",
            "length",
            "format",
            "truncated",
            "ascii",
            "empty",
        ],
    )
    def test_rejects_an_invalid_upload(self, db_session, make_user, filename, data):
        actor = make_user()

        with pytest.raises(OperationError, match="slicing_invalid_source"):
            staging.stage(actor, filename, io.BytesIO(data))

        assert db_session.exec(select(StagingLease)).all() == []

    def test_charges_the_shared_storage_budget(self, db_session, make_user):
        actor = make_user()
        _overlay["staging_max_pending"] = 1
        first = staging.stage(actor, "extra.stl", io.BytesIO(BOX))

        with pytest.raises(OperationError, match="slicing_busy"):
            staging.stage(actor, "extra.stl", io.BytesIO(BOX))

        assert db_session.exec(select(StagingLease.id)).all() == [first.token]
        assert staging.resolve(actor, first).read_bytes() == BOX

    @pytest.mark.parametrize(
        "change",
        [{"filename": "other.stl"}, {"size_bytes": 1}, {"sha256": "f" * 64}],
        ids=["filename", "size", "digest"],
    )
    def test_rejects_a_forged_receipt(self, make_user, change):
        actor = make_user()
        item = staging.stage(actor, "extra.stl", io.BytesIO(BOX))
        offered = item.model_copy(update=change)

        with pytest.raises(OperationError, match="slicing_invalid_source"):
            staging.resolve(actor, offered)

    def test_stream_pins_the_original_receipt_before_iteration(self, make_user):
        actor = make_user()
        receipt = staging.stage(actor, "part.stl", io.BytesIO(BOX))
        path = staging.resolve(actor, receipt)

        chunks, size = staging.open_source(actor, receipt)
        path.unlink()
        path.write_bytes(b"another file")

        assert size == len(BOX)
        assert b"".join(chunks) == BOX
        with pytest.raises(OperationError, match="slicing_expired"):
            staging.open_source(actor, receipt)

    def test_rejects_an_upload_swapped_before_stl_inspection(
        self, db_session, make_user, monkeypatch, tmp_path
    ):
        actor = make_user()
        receive = storage.stream_to_path
        swapped = []

        def substitute(stream, path, **kwargs):
            size = receive(stream, path, **kwargs)
            path.unlink()
            path.symlink_to(tmp_path / "outside")
            swapped.append(path)
            return size

        monkeypatch.setattr(storage, "stream_to_path", substitute)

        with pytest.raises(OperationError, match="slicing_stale"):
            staging.stage(actor, "part.stl", io.BytesIO(BOX))

        assert swapped[0].is_symlink()
        assert db_session.exec(select(StagingLease)).all() == []

    @pytest.mark.parametrize(
        "data", [b"cut", b"x" * len(BOX)], ids=["truncated", "overwritten"]
    )
    def test_stream_stops_on_in_place_changes(self, make_user, data):
        actor = make_user()
        receipt = staging.stage(actor, "part.stl", io.BytesIO(BOX))
        path = staging.resolve(actor, receipt)
        chunks, _ = staging.open_source(actor, receipt)
        path.write_bytes(data)

        with pytest.raises(OSError, match="slicing_expired"):
            next(chunks)

        assert not list(chunks)

    def test_rejects_another_users_staged_source(self, make_user):
        actor = make_user()
        item = staging.stage(actor, "extra.stl", io.BytesIO(BOX))
        caller = make_user(superuser=True)

        with pytest.raises(OperationError, match="slicing_invalid_source"):
            staging.open_source(caller, item)
