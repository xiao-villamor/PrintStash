"""Saved previews pin verified Revision bytes until delivery or disconnection."""

import hashlib
import tempfile

import pytest

from app.core.errors import ErrorKind, OperationError
from app.db.models import SliceStage
from app.db.session import get_session_factory
from app.modules.slicing import service
from app.modules.storage.capacity import CapacityManager
from app.modules.storage.storage_backend.runtime import get_backend
from app.schemas.production_costing import ProjectedCost
from app.schemas.slicing import MAX_GCODE_BYTES, SliceResult
from tests.factories.storage import store_owned_bytes

_GCODE = b"; sampled moves\n" * 80000


@pytest.fixture
def saved(
    db_session,
    local_storage,
    make_user,
    make_file,
    make_model,
    make_slice_request,
    tmp_path,
):
    def create(*, external=False):
        owner = make_user(superuser=True)
        model = make_model()
        source = make_file(model, filename="cube.stl", size_bytes=684)
        if external:
            path = tmp_path / "source.gcode"
            path.write_bytes(_GCODE)
            key = str(path)
        else:
            backend = get_backend()
            key = backend.blob_key(model.slug, 2, "plate.gcode")
            store_owned_bytes(db_session, backend, key, _GCODE, object_kind="artifact")
            path = backend.direct_path(key)
        revision = make_file(
            model,
            filename="plate.gcode",
            path=key,
            external=external,
            size_bytes=len(_GCODE),
            sha256=hashlib.sha256(_GCODE).hexdigest(),
        )
        result = SliceResult(
            sha256=revision.sha256,
            grams=10,
            seconds=60,
            layers=4,
            filament_cost=1,
            cost=ProjectedCost(
                currency="USD", material=1, electricity=None, energy_kwh=None, total=1
            ),
            warnings=(),
        )
        request = make_slice_request(
            owner,
            source,
            stage=SliceStage.SAVED,
            revision_file_id=revision.id,
            result_json=result.model_dump_json(),
            effective_settings_json="{}",
        )
        return owner, request.id, revision, path

    return create


class TestOpenDownload:
    @pytest.mark.parametrize("stop", ["before", "during", "complete"])
    def test_releases_the_materialized_copy(
        self, db_session, saved, tmp_path, monkeypatch, stop
    ):
        owner, slice_id, _, source = saved(external=True)
        capacity = CapacityManager(get_session_factory())
        existing = capacity.transient_claims()
        temporary = tmp_path / "materialized"
        temporary.mkdir()
        monkeypatch.setattr(tempfile, "tempdir", str(temporary))

        chunks, size = service.open_download(db_session, owner, slice_id)
        try:
            assert size == len(_GCODE)
            assert len(list(temporary.iterdir())) == 1
            assert len(capacity.transient_claims()) == len(existing) + 1
            if stop == "during":
                first = next(chunks)
                assert first and first != _GCODE and _GCODE.startswith(first)
            elif stop == "complete":
                assert b"".join(chunks) == _GCODE
                assert not list(temporary.iterdir())
        finally:
            chunks.close()

        assert not list(temporary.iterdir())
        assert capacity.transient_claims() == existing
        assert source.read_bytes() == _GCODE

    @pytest.mark.parametrize(
        "damage", ["missing", "truncated", "oversize", "linked", "directory"]
    )
    def test_refuses_missing_or_unsafe_storage(
        self, db_session, saved, tmp_path, damage
    ):
        owner, slice_id, revision, path = saved()
        if damage == "missing":
            path.unlink()
        elif damage == "truncated":
            path.write_bytes(b"short")
        elif damage == "oversize":
            revision.size_bytes = MAX_GCODE_BYTES + 1
            db_session.commit()
        elif damage == "linked":
            other = tmp_path / "different.gcode"
            path.rename(other)
            path.symlink_to(other)
        else:
            path.unlink()
            path.mkdir()

        with pytest.raises(OperationError, match="slicing_stale") as exc:
            service.open_download(db_session, owner, slice_id)

        assert exc.value.kind == ErrorKind.CONFLICT

    def test_never_returns_a_changed_chunk(self, db_session, saved):
        owner, slice_id, _, path = saved()

        chunks, _ = service.open_download(db_session, owner, slice_id)
        try:
            first = next(chunks)
            assert first == _GCODE[: len(first)]
            with path.open("r+b") as stream:
                stream.seek(-1, 2)
                stream.write(b"x")

            with pytest.raises(OSError):
                next(chunks)
        finally:
            chunks.close()
