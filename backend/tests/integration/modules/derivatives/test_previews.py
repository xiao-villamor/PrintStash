"""Published sets retain usable images independently of primary derivatives."""

import hashlib
import json
import time
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from io import BytesIO

import pytest
import trimesh
from PIL import Image
from sqlmodel import select

from app.core.config import settings
from app.core.time import utcnow
from app.db.models import (
    ArtifactDerivative,
    DerivativeKind,
    DerivativeState,
    JobKind,
    JobState,
    Model,
)
from app.db.session import get_session_factory
from app.modules.derivatives import (
    policy,
    preview_publication,
    previews,
    producers,
    records,
)
from app.modules.derivatives.kinds import PREVIEWS_RECIPE, group
from app.modules.derivatives.preview_source import PreviewSource
from app.modules.library.model_views.previews import resolve, summaries
from app.modules.media.preview_contracts import (
    STRIP_WIDTH,
    PreviewManifest,
    PreviewSpan,
    PublishedView,
    ViewId,
    ViewProfile,
    ViewRole,
    height_for,
)
from app.modules.media.stl_isolation import STLManifest
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_utils import ownership_snapshot
from tests.factories.geometry import three_mf


def _summary(session, artifact, *, root=None):
    model = session.get_one(Model, artifact.model_id)
    return summaries(session, [model], root=root)[artifact.model_id]


@pytest.fixture(autouse=True)
def enabled_preview_default(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings.frozen, "derivatives_previews_enabled", True)


@pytest.fixture
def artifact(stored, local_storage):
    return stored(
        "bracket.stl",
        trimesh.creation.box(extents=(10, 12, 14)).export(file_type="stl"),
    )


@pytest.fixture
def ready(db_session, artifact):
    result = previews.derive(artifact.id)
    assert result.kinds == {DerivativeKind.PREVIEWS: DerivativeState.READY}
    db_session.expire_all()
    return db_session.exec(
        select(ArtifactDerivative).where(
            ArtifactDerivative.file_id == artifact.id,
            ArtifactDerivative.kind == DerivativeKind.PREVIEWS,
        )
    ).one()


@pytest.fixture
def malformed_worker_image(monkeypatch):
    from app.modules.media import mesh_isolation
    from app.modules.media.preview_contracts import PreviewManifest

    original = mesh_isolation.prepared_worker_result

    @contextmanager
    def corrupt_image(*args, **kwargs):
        with original(*args, **kwargs) as (reply, directory):
            manifest = PreviewManifest.model_validate_json(
                reply.payload.rsplit(b"\n", 1)[-1]
            )
            first = manifest.views[0]
            bad = b"x" * first.size
            bundle = directory / "views.bin"
            bundle.write_bytes(bad + bundle.read_bytes()[first.size :])
            changed = first.model_copy(
                update={"sha256": hashlib.sha256(bad).hexdigest()}
            )
            manifest = manifest.model_copy(
                update={"views": (changed, *manifest.views[1:])}
            )
            yield replace(reply, payload=manifest.model_dump_json().encode()), directory

    monkeypatch.setattr(mesh_isolation, "prepared_worker_result", corrupt_image)


def _tamper(monkeypatch, change):
    """Let the real worker run, then alter what it hands to the publisher."""
    from app.modules.media import mesh_isolation
    from app.modules.media.preview_contracts import PreviewManifest

    original = mesh_isolation.prepared_worker_result

    @contextmanager
    def altered(*args, **kwargs):
        with original(*args, **kwargs) as (reply, directory):
            manifest = PreviewManifest.model_validate_json(
                reply.payload.rsplit(b"\n", 1)[-1]
            )
            bundle = directory / "views.bin"
            manifest = change(manifest, bundle, kwargs)
            yield replace(reply, payload=manifest.model_dump_json().encode()), directory

    monkeypatch.setattr(mesh_isolation, "prepared_worker_result", altered)


def _other_source(manifest, bundle, kwargs):
    return manifest.model_copy(update={"source_sha256": "b" * 64})


def _other_recipe(manifest, bundle, kwargs):
    return manifest.model_copy(update={"recipe": manifest.recipe + 1})


def _extra_bundle_byte(manifest, bundle, kwargs):
    bundle.write_bytes(bundle.read_bytes() + b"x")
    return manifest


def _flipped_image_byte(manifest, bundle, kwargs):
    data = bytearray(bundle.read_bytes())
    data[manifest.views[0].offset + 20] ^= 0xFF
    bundle.write_bytes(bytes(data))
    return manifest


def _noncanonical_image(manifest, bundle, kwargs):
    """A valid image whose bytes the canonical seam would not have kept."""
    import io

    from PIL import Image

    data = bundle.read_bytes()
    first = manifest.views[0]
    output = io.BytesIO()
    # Same frame and alpha, but not the WebP the canonical seam would keep.
    Image.open(io.BytesIO(data[: first.size])).save(output, "PNG")
    image = output.getvalue()
    rest = data[first.size :]
    bundle.write_bytes(image + rest)
    views = [
        first.model_copy(
            update={"size": len(image), "sha256": hashlib.sha256(image).hexdigest()}
        )
    ]
    position = len(image)
    for view in manifest.views[1:]:
        views.append(view.model_copy(update={"offset": position}))
        position += view.size
    return manifest.model_copy(update={"views": tuple(views), "size": position})


def _garbled_progress(manifest, bundle, kwargs):
    kwargs["on_chunk"](b"\n\xff:1:6\n")
    return manifest


class TestPreviewPublication:
    def test_cover_pass_does_not_claim_oversized_preview_input(
        self, db_session, make_model, make_file
    ):
        artifact = make_file(
            make_model(),
            filename="large.stl",
            size_bytes=settings.mesh_max_load_mb * 1024 * 1024 + 1,
        )

        assert (
            preview_publication.claim_for_pass(db_session, artifact, execution=None)
            is None
        )
        assert records.rows_for(db_session, artifact) == {}

    @pytest.mark.parametrize(
        ("span", "defect", "reason"),
        [
            ("view", "digest", "preview_digest_mismatch"),
            ("view", "format", "preview_noncanonical_image"),
            ("strip", "digest", "preview_thumbnail_digest_mismatch"),
            ("strip", "format", "preview_noncanonical_thumbnail"),
        ],
    )
    def test_refuses_an_invalid_bundle_at_publication(
        self, db_session, artifact, span, defect, reason
    ):
        def frame(width, name):
            image = Image.new("RGBA", (width, height_for(width)))
            image.paste((30, 60, 90, 255), (10, 10, 20, 20))
            buffer = BytesIO()
            image.save(buffer, "PNG" if (name, defect) == (span, "format") else "WEBP")
            data = buffer.getvalue()
            digest = (
                "0" * 64
                if (name, defect) == (span, "digest")
                else hashlib.sha256(data).hexdigest()
            )
            return data, digest

        image, image_digest = frame(640, "view")
        strip, strip_digest = frame(STRIP_WIDTH, "strip")
        bundle = image + strip
        row = records.begin(
            db_session, artifact, DerivativeKind.PREVIEWS, PREVIEWS_RECIPE, now=utcnow()
        )
        authority = records.attempt(db_session, artifact, row)
        manifest = PreviewManifest(
            recipe=PREVIEWS_RECIPE,
            source_sha256=artifact.sha256,
            profile=ViewProfile.PLANAR,
            center=(0, 0, 0),
            views=(
                PublishedView(
                    id=ViewId.FACE,
                    role=ViewRole.FACE,
                    rotation=((1, 0, 0), (0, 1, 0), (0, 0, 1)),
                    azimuth_degrees=None,
                    elevation_degrees=None,
                    width=640,
                    height=480,
                    view_center=(0, 0),
                    pixels_per_unit=1,
                    offset=0,
                    size=len(image),
                    sha256=image_digest,
                    thumbnail=PreviewSpan(
                        offset=len(image), size=len(strip), sha256=strip_digest
                    ),
                ),
            ),
            size=len(bundle),
        )

        with pytest.raises(ValueError, match=f"^{reason}$"):
            preview_publication.publish(
                artifact,
                authority,
                manifest,
                BytesIO(bundle),
                STLManifest(len(bundle), hashlib.sha256(bundle).hexdigest()),
                started=time.monotonic(),
            )

        assert row.storage_key is None

    def test_marks_unsupported_preview_geometry_skipped(self, db_session, artifact):
        row = records.begin(
            db_session, artifact, DerivativeKind.PREVIEWS, PREVIEWS_RECIPE, now=utcnow()
        )
        authority = records.attempt(db_session, artifact, row)
        db_session.commit()

        result = preview_publication.settle_failure(
            authority, "no_geometry", duration_ms=1
        )

        db_session.refresh(row)
        assert result is DerivativeState.SKIPPED
        assert row.state is DerivativeState.SKIPPED
        assert row.failure_reason == "no_geometry"

    def test_keeps_generated_views_when_disabled(self, db_session, artifact, ready):
        policy.update(db_session, {policy.SettingName.PREVIEWS: False}, commit=False)
        db_session.commit()

        summary = _summary(db_session, artifact)

        assert summary.state == "disabled"
        assert summary.published is None
        assert get_backend().read_bytes(ready.storage_key)

    def test_rejects_invalid_advertised_image(
        self, db_session, artifact, malformed_worker_image
    ):
        assert (
            previews.derive(artifact.id).kinds[DerivativeKind.PREVIEWS]
            is DerivativeState.FAILED
        )
        db_session.expire_all()
        summary = _summary(db_session, artifact)
        assert summary.kind == "artifact"
        assert summary.state == "failed"
        assert summary.published is None
        assert (
            records.rows_for(db_session, artifact)[DerivativeKind.PREVIEWS].storage_key
            is None
        )

    @pytest.mark.parametrize(
        ("change", "reason"),
        [
            (_other_source, "invalid_source"),
            (_other_recipe, "invalid_source"),
            (_extra_bundle_byte, "invalid_source"),
            (_flipped_image_byte, "invalid_source"),
            (_noncanonical_image, "invalid_source"),
            (_garbled_progress, "worker_failed"),
        ],
        ids=[
            "source",
            "recipe",
            "bundle-size",
            "image-digest",
            "noncanonical-image",
            "garbled-progress",
        ],
    )
    def test_publishes_nothing_the_worker_cannot_vouch_for(
        self, db_session, artifact, monkeypatch, change, reason
    ):
        _tamper(monkeypatch, change)
        assert (
            previews.derive(artifact.id).kinds[DerivativeKind.PREVIEWS]
            is DerivativeState.FAILED
        )
        db_session.expire_all()
        row = records.rows_for(db_session, artifact)[DerivativeKind.PREVIEWS]
        assert (row.failure_reason, row.storage_key) == (reason, None)

    def test_does_not_rederive_a_ready_set(self, db_session, artifact, ready):
        assert previews.derive(artifact.id).kinds == {}
        db_session.expire_all()
        assert (
            records.rows_for(db_session, artifact)[DerivativeKind.PREVIEWS].storage_key
            == ready.storage_key
        )

    def test_yields_to_a_superseding_attempt(self, db_session, artifact, monkeypatch):
        def supersede(manifest, bundle, kwargs):
            # A reset or retry claims the subject while this batch renders.
            with get_session_factory().scoped_session() as session:
                file = session.get(type(artifact), artifact.id)
                records.reset(session, file, {DerivativeKind.PREVIEWS: PREVIEWS_RECIPE})
                session.commit()
                records.begin(
                    session,
                    file,
                    DerivativeKind.PREVIEWS,
                    PREVIEWS_RECIPE,
                    now=utcnow(),
                )
                session.commit()
            return manifest

        _tamper(monkeypatch, supersede)
        assert previews.derive(artifact.id).kinds == {}
        db_session.expire_all()
        row = records.rows_for(db_session, artifact)[DerivativeKind.PREVIEWS]
        assert (row.state, row.storage_key) == (DerivativeState.RUNNING, None)

    def test_keeps_previous_recipe_images_during_replacement(
        self, db_session, artifact, ready, monkeypatch
    ):
        monkeypatch.setattr(
            "app.modules.library.model_views.previews.PREVIEWS_RECIPE",
            PREVIEWS_RECIPE + 1,
        )
        records.begin(
            db_session,
            artifact,
            DerivativeKind.PREVIEWS,
            PREVIEWS_RECIPE + 1,
            now=utcnow(),
        )
        db_session.commit()
        summary = _summary(db_session, artifact)
        assert summary.state == "running"
        _, manifest = resolve(
            db_session,
            artifact.model_id,
            summary.published.manifest_url.rsplit("/", 1)[1],
        )
        assert manifest.recipe == PREVIEWS_RECIPE
        assert [view.id for view in manifest.views] == [
            "orbit-0",
            "orbit-1",
            "orbit-2",
            "orbit-3",
        ]

    def test_publishes_known_camera_frames(self, db_session, artifact, ready):
        summary = _summary(db_session, artifact)
        _, manifest = resolve(
            db_session,
            artifact.model_id,
            summary.published.manifest_url.rsplit("/", 1)[1],
        )
        assert manifest.file_id == artifact.id
        assert [view.azimuth_degrees for view in manifest.views[:4]] == [
            -35,
            55,
            145,
            235,
        ]
        data = get_backend().read_bytes(ready.storage_key)
        for view in manifest.views:
            assert (
                hashlib.sha256(data[view.offset : view.offset + view.size]).hexdigest()
                == view.sha256
            )

    def test_preserves_primary_cover_while_pending(
        self, db_session, artifact, make_derivative
    ):
        producers.derive_mesh(artifact.id)
        db_session.expire_all()
        assert artifact.thumbnail_path is not None
        previous = get_backend().read_bytes(artifact.thumbnail_path)
        records.begin(
            db_session, artifact, DerivativeKind.PREVIEWS, PREVIEWS_RECIPE, now=utcnow()
        )
        db_session.commit()
        db_session.refresh(artifact)
        assert get_backend().read_bytes(artifact.thumbnail_path) == previous

    def test_keeps_unknown_cover_camera_explicit(self, db_session, artifact, ready):
        summary = _summary(db_session, artifact)
        assert summary.cover_camera == "unknown"
        assert all(view.role != "cover" for view in summary.published.views)

    def test_isolates_secondary_failure(self, db_session, stored, make_derivative):
        artifact = stored("broken.stl", b"not geometry")
        make_derivative(artifact, DerivativeKind.THUMBNAIL, storage_key="existing.webp")
        assert (
            previews.derive(artifact.id).kinds[DerivativeKind.PREVIEWS]
            is DerivativeState.FAILED
        )
        db_session.expire_all()
        rows = records.rows_for(db_session, artifact)
        assert rows[DerivativeKind.THUMBNAIL].state is DerivativeState.READY

    def test_preserves_valid_generation_during_replacement(
        self, db_session, artifact, ready
    ):
        previous = ready.storage_key
        records.begin(
            db_session, artifact, DerivativeKind.PREVIEWS, PREVIEWS_RECIPE, now=utcnow()
        )
        db_session.commit()
        summary = _summary(db_session, artifact)
        assert summary.state == "running"
        assert len(summary.published.views) == 4
        assert get_backend().read_bytes(previous)

    def test_regenerates_views_after_the_published_storage_root_moves(
        self, client, auth_headers, db_session, artifact, ready, tmp_path
    ):
        ready.storage_key = str(tmp_path / "old-vault" / "files" / "views.bin")
        db_session.add(ready)
        db_session.commit()
        stale_view = _summary(db_session, artifact).published.views[0].url
        unavailable = client.get(stale_view, headers=auth_headers)
        assert unavailable.status_code == 410
        assert unavailable.json()["detail"] == "preview_bytes_unavailable"

        queued = client.post(
            f"/api/v1/models/{artifact.model_id}/previews/regenerate",
            headers=auth_headers,
        )
        assert queued.status_code == 202, queued.text
        assert previews.derive(artifact.id).kinds == {
            DerivativeKind.PREVIEWS: DerivativeState.READY
        }
        db_session.expire_all()
        rebuilt_view = _summary(db_session, artifact).published.views[0].url
        response = client.get(rebuilt_view, headers=auth_headers)
        assert response.status_code == 200, response.text
        assert response.headers["content-type"] == "image/webp"

    def test_preserves_valid_generation_after_failed_retry(
        self, db_session, artifact, ready
    ):
        begun = records.begin(
            db_session, artifact, DerivativeKind.PREVIEWS, PREVIEWS_RECIPE, now=utcnow()
        )
        authority = records.attempt(db_session, artifact, begun)
        records.mark_failed(
            db_session, authority, "renderer_failed", now=utcnow(), deterministic=True
        )
        db_session.commit()
        records.reset(db_session, artifact, {DerivativeKind.PREVIEWS: PREVIEWS_RECIPE})
        db_session.commit()
        summary = _summary(db_session, artifact)
        assert summary.state == "queued"
        assert summary.reason is None
        assert len(summary.published.views) == 4

    def test_cancels_optional_work_durably(self, db_session, artifact, make_derivative):
        make_derivative(artifact, DerivativeKind.THUMBNAIL)
        records.cancel(
            db_session,
            artifact,
            {DerivativeKind.PREVIEWS: PREVIEWS_RECIPE},
            now=utcnow(),
        )
        db_session.commit()
        source = PreviewSource(group(JobKind.DERIVATIVES_PREVIEWS))
        assert source.pending(db_session, now=utcnow(), limit=20) == []
        assert (
            records.rows_for(db_session, artifact)[DerivativeKind.THUMBNAIL].state
            is DerivativeState.READY
        )

    def test_owns_every_published_byte(self, db_session, ready):
        census = ownership_snapshot(db_session, discover=False)
        assert ready.storage_key in census.claimed_keys
        assert get_backend().object_info(ready.storage_key).size > 0

    def test_does_not_mix_revisions(self, db_session, artifact, ready, make_file):
        from app.db.models import Model

        newer = make_file(db_session.get(Model, artifact.model_id), filename="new.stl")
        summary = _summary(db_session, artifact)
        assert summary.file_id == newer.id
        assert summary.state == "pending"
        assert summary.published is None

    def test_hides_trashed_artifacts(self, db_session, artifact, ready):
        artifact.deleted_at = utcnow()
        db_session.add(artifact)
        db_session.commit()
        summary = _summary(db_session, artifact)
        assert summary.kind == "none"

    def test_withholds_views_rendered_from_replaced_bytes(
        self, db_session, artifact, ready
    ):
        # A linked Library rescan may replace an Artifact's content in place.
        artifact.sha256 = "b" * 64
        db_session.add(artifact)
        db_session.commit()
        summary = _summary(db_session, artifact)
        assert summary.state == "pending"
        assert summary.published is None

    def test_raises_on_a_corrupt_stored_manifest(self, db_session, artifact, ready):
        from pydantic import ValidationError

        ready.output_json = "{}"
        db_session.add(ready)
        db_session.commit()
        with pytest.raises(ValidationError):
            summaries(db_session, [db_session.get_one(Model, artifact.model_id)])

    def test_addresses_shared_delivery_routes(self, db_session, artifact, ready):
        root = "/api/v1/share/token"
        summary = _summary(db_session, artifact, root=root)
        assert summary.published.manifest_url.startswith(root + "/previews/")
        assert all(
            view.url.startswith(summary.published.manifest_url + "/")
            for view in summary.published.views
        )
        with pytest.raises(ValueError, match="needs_one_model"):
            model = db_session.get_one(Model, artifact.model_id)
            summaries(db_session, [model, model], root=root)

    def test_applies_3mf_instance_placement(self, db_session, stored):
        mesh = trimesh.creation.box(extents=(10, 12, 14))
        file = stored(
            "placed.3mf",
            three_mf(
                meshes={1: mesh},
                assemblies={2: [(1, "1 0 0 0 1 0 0 0 1 10 20 30")]},
                build=((2, "1 0 0 0 1 0 0 0 1 50 0 0"),),
            ),
        )
        assert (
            previews.derive(file.id).kinds[DerivativeKind.PREVIEWS]
            is DerivativeState.READY
        )
        summary = _summary(db_session, file)
        _, manifest = resolve(
            db_session,
            file.model_id,
            summary.published.manifest_url.rsplit("/", 1)[1],
        )
        assert manifest.center == pytest.approx((60, 20, 30))


class TestPreviewAdmission:
    def test_favors_queued_primary_work(
        self, db_session, artifact, make_derivative, make_job
    ):
        make_derivative(artifact, DerivativeKind.THUMBNAIL)
        make_job(kind=JobKind.DERIVATIVES_MESH, subject="file/999")
        source = PreviewSource(group(JobKind.DERIVATIVES_PREVIEWS))
        assert source.pending(db_session, now=utcnow(), limit=20) == []

    def test_allows_progress_during_continuous_ingestion(
        self, db_session, artifact, make_derivative, make_job
    ):
        make_derivative(artifact, DerivativeKind.THUMBNAIL)
        make_job(
            kind=JobKind.DERIVATIVES_MESH,
            subject="file/999",
            created_at=utcnow() - timedelta(minutes=3),
        )
        source = PreviewSource(group(JobKind.DERIVATIVES_PREVIEWS))
        now = utcnow()
        assert source.pending(db_session, now=now, limit=20) == []
        items = source.pending(db_session, now=now + timedelta(minutes=3), limit=20)
        assert [item.subject_key for item in items] == [f"file/{artifact.id}"]
        assert items[0].priority.value == "backfill"

    def test_waits_for_the_primary_attempt(self, db_session, artifact):
        source = PreviewSource(group(JobKind.DERIVATIVES_PREVIEWS))
        assert source.pending(db_session, now=utcnow(), limit=20) == []

    def test_waits_for_a_cover_due_for_regeneration(
        self, db_session, artifact, make_derivative, make_derivative_group_regeneration
    ):
        make_derivative(
            artifact,
            DerivativeKind.THUMBNAIL,
            updated_at=utcnow() - timedelta(minutes=5),
        )
        # "Recreate all images": the cover pass owes this Model again.
        make_derivative_group_regeneration(
            JobKind.DERIVATIVES_MESH, DerivativeKind.THUMBNAIL, requested_at=utcnow()
        )
        source = PreviewSource(group(JobKind.DERIVATIVES_PREVIEWS))
        assert source.pending(db_session, now=utcnow(), limit=20) == []

    def test_admits_only_one_secondary_batch(
        self, db_session, artifact, make_derivative, make_job
    ):
        make_derivative(artifact, DerivativeKind.THUMBNAIL)
        make_job(kind=JobKind.DERIVATIVES_PREVIEWS, subject="file/999")
        source = PreviewSource(group(JobKind.DERIVATIVES_PREVIEWS))
        assert source.pending(db_session, now=utcnow(), limit=20) == []


@pytest.fixture
def cached_remote(artifact, tmp_path):
    from app.modules.storage.artifact_materializer import (
        ArtifactMaterializer,
        CachePolicy,
    )
    from app.modules.storage.materializer_runtime import (
        bind_materializer,
        get_materializer,
    )
    from app.modules.storage.storage_backend.runtime import bind_backend
    from tests.fakes.counting_remote_storage import CountingRemoteStorage

    old_backend, old_cache = get_backend(), get_materializer()
    remote = CountingRemoteStorage()
    cache = ArtifactMaterializer(
        tmp_path / "cache", lambda: CachePolicy(enabled=True, headroom_bytes=0)
    )
    bind_backend(remote)
    bind_materializer(cache)
    try:
        yield remote, cache
    finally:
        bind_backend(old_backend)
        bind_materializer(old_cache)


class TestPreviewRemoteCache:
    def test_reuses_a_warm_remote_artifact(self, db_session, artifact, cached_remote):
        from app.modules.storage.artifact_content import resolve as resolve_artifact

        remote, _ = cached_remote
        with resolve_artifact(artifact).materialize() as source:
            assert hashlib.sha256(source.read_bytes()).hexdigest() == artifact.sha256
        initial = remote.bytes_read
        assert (
            previews.derive(artifact.id).kinds[DerivativeKind.PREVIEWS]
            is DerivativeState.READY
        )
        assert remote.bytes_read == initial

    def test_materializes_after_a_cache_miss(self, artifact, cached_remote):
        remote, _ = cached_remote
        assert (
            previews.derive(artifact.id).kinds[DerivativeKind.PREVIEWS]
            is DerivativeState.READY
        )
        assert remote.bytes_read == artifact.size_bytes

    def test_materializes_with_the_cache_disabled(self, artifact, cached_remote):
        from app.modules.storage.materializer_runtime import bind_materializer

        bind_materializer(None)
        remote, _ = cached_remote
        assert (
            previews.derive(artifact.id).kinds[DerivativeKind.PREVIEWS]
            is DerivativeState.READY
        )
        assert remote.bytes_read == artifact.size_bytes

    def test_materializes_after_host_cache_eviction(self, artifact, cached_remote):
        from app.modules.storage.artifact_content import resolve as resolve_artifact

        remote, cache = cached_remote
        with resolve_artifact(artifact).materialize() as source:
            assert source.is_file()
        before = remote.bytes_read
        cache.clear()
        assert (
            previews.derive(artifact.id).kinds[DerivativeKind.PREVIEWS]
            is DerivativeState.READY
        )
        assert remote.bytes_read - before == artifact.size_bytes


class TestPreviewLimits:
    def test_refuses_oversized_sources_without_invalidating_artifact(
        self, db_session, artifact
    ):
        from app.core.config import settings

        # VAULT_MESH_MAX_LOAD_MB, shared with every other mesh path.
        artifact.size_bytes = settings.mesh_max_load_mb * 1024 * 1024 + 1
        db_session.add(artifact)
        db_session.commit()
        assert (
            previews.derive(artifact.id).kinds[DerivativeKind.PREVIEWS]
            is DerivativeState.FAILED
        )
        db_session.expire_all()
        row = records.rows_for(db_session, artifact)[DerivativeKind.PREVIEWS]
        assert row.failure_reason == "resource_limit"
        assert artifact.deleted_at is None

    def test_reports_progress_between_published_views(self, artifact):
        observed = []
        assert (
            previews.derive(
                artifact.id, progress=lambda done, total: observed.append((done, total))
            ).kinds[DerivativeKind.PREVIEWS]
            is DerivativeState.READY
        )
        assert observed == [(index, 4) for index in range(1, 5)]


class TestPreviewLinkedSources:
    def test_uses_descriptor_pinned_mounted_bytes(
        self, tmp_path, make_external_library, make_model, make_file, local_storage
    ):
        content = trimesh.creation.box().export(file_type="stl")
        path = tmp_path / "mounted.stl"
        path.write_bytes(content)
        library = make_external_library(tmp_path, root_identity=None)
        artifact = make_file(
            make_model(),
            filename=path.name,
            external=True,
            path=str(path),
            external_library_id=library.id,
            source_key=path.name,
            size_bytes=len(content),
            sha256=hashlib.sha256(content).hexdigest(),
        )
        assert (
            previews.derive(artifact.id).kinds[DerivativeKind.PREVIEWS]
            is DerivativeState.READY
        )
        assert path.read_bytes() == content


class TestPreviewModes:
    def test_mode_changes_replace_existing_views(self, db_session, artifact, ready):
        assert len(_summary(db_session, artifact).published.views) == 4
        policy.update(db_session, {policy.SettingName.PREVIEW_POLES: True})
        assert DerivativeKind.PREVIEWS in records.needed(
            db_session,
            artifact,
            {DerivativeKind.PREVIEWS: PREVIEWS_RECIPE},
            now=utcnow(),
        )
        assert previews.derive(artifact.id).kinds == {
            DerivativeKind.PREVIEWS: DerivativeState.READY
        }
        db_session.expire_all()
        summary = _summary(db_session, artifact)
        assert [view.id for view in summary.published.views] == [
            "orbit-0",
            "orbit-1",
            "orbit-2",
            "orbit-3",
            "top",
            "bottom",
        ]
        policy.update(db_session, {policy.SettingName.PREVIEW_POLES: False})
        # The smaller selection applies immediately, before replacement finishes.
        assert len(_summary(db_session, artifact).published.views) == 4
        assert previews.derive(artifact.id).kinds == {
            DerivativeKind.PREVIEWS: DerivativeState.READY
        }
        db_session.expire_all()
        from app.modules.media.preview_contracts import PreviewManifest

        row = records.rows_for(db_session, artifact)[DerivativeKind.PREVIEWS]
        assert len(PreviewManifest.model_validate_json(row.output_json).views) == 4

    def test_mode_change_fences_an_inflight_batch(self, db_session, artifact):
        row = records.begin(
            db_session, artifact, DerivativeKind.PREVIEWS, PREVIEWS_RECIPE, now=utcnow()
        )
        attempt = records.attempt(db_session, artifact, row)
        db_session.commit()
        policy.update(db_session, {policy.SettingName.PREVIEW_POLES: True})
        with pytest.raises(records.AttemptSuperseded):
            records.claim_running(db_session, attempt)

    def test_hides_old_camera_profiles_until_replaced(
        self, db_session, artifact, ready
    ):
        from app.modules.media.preview_contracts import PreviewManifest, ViewProfile

        manifest = PreviewManifest.model_validate_json(ready.output_json)
        ready.recipe_version = PREVIEWS_RECIPE - 1
        ready.output_json = manifest.model_copy(
            update={"recipe": PREVIEWS_RECIPE - 1, "profile": ViewProfile.PLANAR}
        ).model_dump_json()
        db_session.add(ready)
        db_session.commit()
        summary = _summary(db_session, artifact)
        assert summary.state == "pending"
        assert summary.published is None


def _views_row(db_session, artifact):
    db_session.expire_all()
    return records.rows_for(db_session, artifact).get(DerivativeKind.PREVIEWS)


class TestCoverPassViews:
    """The cover Job renders the views from its own mesh load."""

    def test_publishes_views_from_the_cover_pass(self, db_session, artifact):
        outcome = producers.derive_mesh(artifact.id)

        assert outcome.kinds[DerivativeKind.PREVIEWS] is DerivativeState.READY
        row = _views_row(db_session, artifact)
        assert (row.state, row.attempts) == (DerivativeState.READY, 1)
        summary = _summary(db_session, artifact)
        assert [view.id for view in summary.published.views] == [
            "orbit-0",
            "orbit-1",
            "orbit-2",
            "orbit-3",
        ]

    def test_publishes_the_bytes_the_batch_would(self, db_session, artifact):
        producers.derive_mesh(artifact.id)
        from_pass = get_backend().read_bytes(
            _views_row(db_session, artifact).storage_key
        )
        with get_session_factory().scoped_session() as session:
            file = session.get(type(artifact), artifact.id)
            # An audit-style invalidation: the batch renders the set again.
            records.invalidate(session, file, [DerivativeKind.PREVIEWS])
            session.commit()

        assert previews.derive(artifact.id).kinds == {
            DerivativeKind.PREVIEWS: DerivativeState.READY
        }
        from_batch = get_backend().read_bytes(
            _views_row(db_session, artifact).storage_key
        )
        assert from_batch == from_pass

    def test_includes_poles_when_enabled(self, db_session, artifact):
        policy.update(
            db_session, {policy.SettingName.PREVIEW_POLES: True}, commit=False
        )
        db_session.commit()

        producers.derive_mesh(artifact.id)

        manifest = json.loads(_views_row(db_session, artifact).output_json)
        assert [view["id"] for view in manifest["views"]][-2:] == ["top", "bottom"]

    def test_claims_no_views_while_previews_are_disabled(self, db_session, artifact):
        policy.update(db_session, {policy.SettingName.PREVIEWS: False}, commit=False)
        db_session.commit()

        outcome = producers.derive_mesh(artifact.id)

        assert DerivativeKind.PREVIEWS not in outcome.kinds
        assert _views_row(db_session, artifact) is None

    def test_keeps_an_already_ready_set(self, db_session, artifact, ready):
        producers.derive_mesh(artifact.id)

        row = _views_row(db_session, artifact)
        assert (row.storage_key, row.attempts) == (ready.storage_key, ready.attempts)

    def test_leaves_views_to_the_batch_when_the_cover_owes_nothing(
        self, db_session, artifact
    ):
        policy.update(db_session, {policy.SettingName.PREVIEWS: False}, commit=False)
        db_session.commit()
        producers.derive_mesh(artifact.id)
        policy.update(db_session, {policy.SettingName.PREVIEWS: True}, commit=False)
        db_session.commit()

        assert producers.derive_mesh(artifact.id).kinds == {}
        assert _views_row(db_session, artifact) is None

    def test_records_the_load_refusal_of_an_unreadable_source(
        self, db_session, stored, local_storage
    ):
        artifact = stored("broken.stl", b"not geometry")

        outcome = producers.derive_mesh(artifact.id)

        assert outcome.kinds[DerivativeKind.PREVIEWS] is DerivativeState.FAILED
        row = _views_row(db_session, artifact)
        # Deterministic, as the batch records it: no second load is scheduled.
        assert (row.failure_reason, row.next_attempt_at) == ("invalid_source", None)

    def test_leaves_views_retryable_when_the_worker_dies(
        self, db_session, artifact, monkeypatch
    ):
        from app.modules.media import mesh_isolation
        from app.modules.media.mesh_contracts import ThumbnailFailureReason

        def crash(*args, **kwargs):
            raise mesh_isolation.MeshWorkerError(ThumbnailFailureReason.WORKER_FAILED)

        monkeypatch.setattr(mesh_isolation, "generate", crash)

        outcome = producers.derive_mesh(artifact.id)

        assert outcome.kinds[DerivativeKind.PREVIEWS] is DerivativeState.FAILED
        row = _views_row(db_session, artifact)
        assert row.failure_reason == "worker_failed"
        assert row.next_attempt_at is not None

    def test_yields_views_to_a_superseding_attempt(
        self, db_session, artifact, monkeypatch
    ):
        from app.modules.derivatives import preview_publication

        original = preview_publication.publish

        def supersede(file, *args, **kwargs):
            # A regeneration claims the views while the cover pass publishes.
            with get_session_factory().scoped_session() as session:
                row = session.get(type(artifact), artifact.id)
                records.begin(
                    session, row, DerivativeKind.PREVIEWS, PREVIEWS_RECIPE, now=utcnow()
                )
                session.commit()
            return original(file, *args, **kwargs)

        monkeypatch.setattr(preview_publication, "publish", supersede)

        outcome = producers.derive_mesh(artifact.id)

        assert DerivativeKind.PREVIEWS not in outcome.kinds
        assert outcome.kinds[DerivativeKind.THUMBNAIL] is DerivativeState.READY
        row = _views_row(db_session, artifact)
        assert (row.state, row.storage_key) == (DerivativeState.RUNNING, None)

    def test_rebuilds_views_with_a_regenerated_cover(
        self, db_session, artifact, ready, make_derivative_group_regeneration
    ):
        attempts, published = ready.attempts, ready.storage_key
        requested = utcnow()
        for definition, kind in (
            (JobKind.DERIVATIVES_PREVIEWS, DerivativeKind.PREVIEWS),
            (JobKind.DERIVATIVES_MESH, DerivativeKind.THUMBNAIL),
        ):
            make_derivative_group_regeneration(definition, kind, requested_at=requested)

        outcome = producers.derive_mesh(artifact.id)

        assert outcome.kinds[DerivativeKind.PREVIEWS] is DerivativeState.READY
        row = _views_row(db_session, artifact)
        assert row.attempts == attempts + 1
        assert row.storage_key != published

    @pytest.mark.parametrize("width", [320, 1280], ids=str)
    def test_keeps_large_views_independent_of_card_image_quality(
        self, db_session, artifact, monkeypatch, width
    ):
        from app.core.config import _overlay

        # What saving "Model image quality" in Settings leaves in effect.
        monkeypatch.setitem(_overlay, "model_thumbnail_width", width)

        producers.derive_mesh(artifact.id)

        manifest = json.loads(_views_row(db_session, artifact).output_json)
        assert {(v["width"], v["height"]) for v in manifest["views"]} == {(1280, 960)}
        card = db_session.exec(
            select(ArtifactDerivative).where(
                ArtifactDerivative.file_id == artifact.id,
                ArtifactDerivative.kind == DerivativeKind.THUMBNAIL,
            )
        ).one()
        card_output = json.loads(card.output_json)
        assert (card_output["width"], card_output["height"]) == (width, width * 3 // 4)


class TestCoverPassRecovery:
    """Views a cover pass claimed never wait out the stale window."""

    def test_gives_new_views_back_when_the_cover_pass_crashes(
        self, db_session, artifact, monkeypatch
    ):
        from app.modules.media import mesh_isolation

        working = mesh_isolation.generate

        def crash(*args, **kwargs):
            raise RuntimeError("renderer segfaulted")

        monkeypatch.setattr(mesh_isolation, "generate", crash)

        with pytest.raises(RuntimeError):
            producers.derive_mesh(artifact.id)

        assert _views_row(db_session, artifact) is None
        monkeypatch.setattr(mesh_isolation, "generate", working)
        assert previews.derive(artifact.id).kinds == {
            DerivativeKind.PREVIEWS: DerivativeState.READY
        }

    def test_restores_the_row_a_crashed_cover_pass_replaced(
        self, db_session, artifact, make_derivative, monkeypatch
    ):
        from app.modules.media import mesh_isolation

        retry_at = utcnow() - timedelta(minutes=1)
        make_derivative(
            artifact,
            DerivativeKind.PREVIEWS,
            state=DerivativeState.FAILED,
            failure_reason="timeout",
            next_attempt_at=retry_at,
        )

        def crash(*args, **kwargs):
            raise RuntimeError("renderer segfaulted")

        monkeypatch.setattr(mesh_isolation, "generate", crash)

        with pytest.raises(RuntimeError):
            producers.derive_mesh(artifact.id)

        row = _views_row(db_session, artifact)
        assert (row.state, row.attempts, row.failure_reason) == (
            DerivativeState.FAILED,
            1,
            "timeout",
        )
        assert row.next_attempt_at.replace(tzinfo=None) == retry_at.replace(tzinfo=None)

    def test_finishes_views_a_dead_cover_pass_stranded(
        self, db_session, artifact, make_derivative
    ):
        policy.update(db_session, {policy.SettingName.PREVIEWS: False}, commit=False)
        db_session.commit()
        producers.derive_mesh(artifact.id)
        policy.update(db_session, {policy.SettingName.PREVIEWS: True}, commit=False)
        db_session.commit()
        # The previous cover pass claimed the views, then its process died.
        make_derivative(
            artifact, DerivativeKind.PREVIEWS, state=DerivativeState.RUNNING
        )

        outcome = producers.derive_mesh(artifact.id)

        assert outcome.kinds == {DerivativeKind.PREVIEWS: DerivativeState.READY}

    def test_leaves_views_the_batch_is_rendering(
        self, db_session, artifact, make_derivative, make_job
    ):
        claimed = make_derivative(
            artifact, DerivativeKind.PREVIEWS, state=DerivativeState.RUNNING
        )
        make_job(
            kind=JobKind.DERIVATIVES_PREVIEWS,
            state=JobState.RUNNING,
            subject=f"file/{artifact.id}",
        )

        outcome = producers.derive_mesh(artifact.id)

        assert DerivativeKind.PREVIEWS not in outcome.kinds
        row = _views_row(db_session, artifact)
        assert (row.state, row.attempt_token) == (
            DerivativeState.RUNNING,
            claimed.attempt_token,
        )

    @pytest.mark.parametrize("hook", ["on_failure", "cancel"])
    def test_cover_job_hooks_turn_stranded_views_into_a_retry(
        self, db_session, artifact, make_derivative, hook
    ):
        from app.modules.derivatives.jobs import definitions

        make_derivative(
            artifact, DerivativeKind.PREVIEWS, state=DerivativeState.RUNNING
        )
        (cover,) = [d for d in definitions() if d.name is JobKind.DERIVATIVES_MESH]

        if hook == "on_failure":
            cover.on_failure(db_session, f"file/{artifact.id}", "worker_failed")
        else:
            cover.cancel(db_session, f"file/{artifact.id}")
        db_session.commit()

        row = _views_row(db_session, artifact)
        assert (row.state, row.failure_reason) == (
            DerivativeState.FAILED,
            "worker_failed",
        )
        assert row.next_attempt_at is not None
