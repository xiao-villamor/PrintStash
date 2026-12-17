"""Batched Model response composition and related-row loading."""

from __future__ import annotations

import json
from collections import defaultdict
from functools import lru_cache
from typing import Optional

from printstash_core.mesh.measurements import encode_volume
from pydantic import ValidationError
from sqlalchemy import Select, and_, bindparam, case, func, text
from sqlmodel import Session, select

from app.core.time import ensure_utc
from app.db.models import (
    FilamentProfile,
    File,
    FileRevisionStatus,
    FileTagLink,
    FileType,
    GeometryFingerprint,
    Metadata,
    Model,
    ModelStar,
    ModelTagLink,
    Printer,
    PrinterFile,
    PrintJob,
    PrintJobState,
    Tag,
    User,
)
from app.db.scopes import live
from app.modules.derivatives.kinds import MESH_TYPES
from app.modules.derivatives.sliced_reads import meshless_archives
from app.modules.identity import rbac
from app.modules.library import collection_tree
from app.modules.library.volume_metadata import read_volume
from app.modules.media.fingerprints import ALGORITHM_VERSION
from app.modules.media.sliced_archive import SlicedGeometry
from app.modules.printing.costing import (
    cost_profiles,
    match_cost_profile,
)
from app.schemas.models import (
    FileRead,
    MetadataRead,
    ModelBoundingBoxRead,
    ModelListItem,
    ModelPrinterPresenceRead,
    PrintSummaryRead,
)
from app.schemas.orca import OrcaNativeContext

from .extensions import similarity_summaries
from .thumbnails import thumb_url
from .viewer_meshes import viewer_mesh_urls

# ---------------------------------------------------------------------------
# Shared building blocks
# ---------------------------------------------------------------------------


def collection_name_for(model: Model) -> Optional[str]:
    """Resolve the collection name from the FK-joined relationship."""
    return model.collection_rel.path if model.collection_rel else None


def metadata_read(
    session: Session,
    metadata: Metadata,
    profiles: list[FilamentProfile] | None = None,
) -> MetadataRead:
    data = metadata.model_dump()
    data["volume_measurement"] = encode_volume(read_volume(metadata))
    raw_context = data.pop("native_context_json", None)
    if raw_context:
        try:
            parsed_context = json.loads(raw_context)
        except TypeError, ValueError:
            parsed_context = None
        try:
            data["native_context"] = OrcaNativeContext.model_validate(parsed_context)
        except ValidationError:
            data["native_context"] = None
    if profiles is None:
        profiles = cost_profiles(session)
    profile = match_cost_profile(profiles, metadata)
    if profile and profile.cost_per_kg is not None and metadata.filament_weight_g:
        data["filament_cost"] = round(
            metadata.filament_weight_g * profile.cost_per_kg / 1000,
            4,
        )
    return MetadataRead(**data)


def _file_tag_names(
    session: Session, file_ids: list[int] | Select
) -> dict[int, list[str]]:
    if isinstance(file_ids, list) and not file_ids:
        return {}
    result: dict[int, list[str]] = defaultdict(list)
    rows = session.exec(
        select(FileTagLink.file_id, Tag.name)
        .join(Tag, Tag.id == FileTagLink.tag_id)
        .where(FileTagLink.file_id.in_(file_ids), live(Tag))  # type: ignore[union-attr]
        .order_by(FileTagLink.file_id.asc(), Tag.name.asc())  # type: ignore[attr-defined]
    ).all()
    for file_id, name in rows:
        if file_id is not None:
            result[file_id].append(name)
    return dict(result)


def _file_reads_with_revisions(
    session: Session, files_with_meta: list, model_id: int
) -> list[FileRead]:
    """Build FileReads with derived G-code revision numbers (1-based, by version)."""
    # One narrow read for the Model, independent of its number of Artifacts.
    # Components, stale source bytes and incomplete calculations are not a
    # whole-file geometric fingerprint. This retrieval key is not proof of equality.
    geometric_hashes = dict(
        session.exec(
            select(GeometryFingerprint.file_id, GeometryFingerprint.physical_hash_0)
            .join(File, File.id == GeometryFingerprint.file_id)
            .where(
                File.model_id == model_id,
                live(File),
                GeometryFingerprint.source_sha256 == File.sha256,
                GeometryFingerprint.algorithm_version == ALGORITHM_VERSION,
                GeometryFingerprint.component_index == 0,
                GeometryFingerprint.state == "ready",
            )
        ).all()
    )
    gcode_revision_numbers: dict[int, int] = {}
    gcode_counts: dict[int, int] = defaultdict(int)
    for f, _md in files_with_meta:
        if f.file_type == FileType.GCODE and f.id is not None:
            gcode_counts[f.design_version_id] += 1
            gcode_revision_numbers[f.id] = gcode_counts[f.design_version_id]
    tags_by_file = _file_tag_names(
        session,
        [f.id for f, _md in files_with_meta if f.id is not None],
    )
    meshless = meshless_archives(session, [model_id])
    profiles = cost_profiles(session)
    viewer_meshes = viewer_mesh_urls(session, model_id)
    return [
        FileRead(
            sliced_geometry=SlicedGeometry.GCODE_ONLY if f.id in meshless else None,
            id=f.id,  # type: ignore[arg-type]
            model_id=f.model_id,
            design_version_id=f.design_version_id,
            original_filename=f.original_filename,
            file_type=f.file_type,
            version=f.version,
            gcode_revision_number=gcode_revision_numbers.get(f.id),
            size_bytes=f.size_bytes,
            sha256=f.sha256,
            geometric_sha256=geometric_hashes.get(f.id),
            revision_label=f.revision_label,
            revision_status=f.revision_status,
            revision_notes=f.revision_notes,
            is_recommended=f.is_recommended,
            is_external=f.is_external,
            uploaded_at=f.uploaded_at,
            tags=tags_by_file.get(f.id, []),
            metadata=metadata_read(session, md, profiles) if md else None,
            viewer_mesh_url=viewer_meshes.get(f.id),
        )
        for f, md in files_with_meta
    ]


def _model_tag_names(session: Session, model_ids: list[int]) -> dict[int, list[str]]:
    """Load only one card batch's tag links and labels, without Model joins."""
    # The ORM's many-to-many selectin loader joins the Model catalog again.
    # Stale SQLite statistics can turn that join into a whole-catalog scan.
    # Read links and then tags by their own keys, without a parent-table join.
    if session.get_bind().dialect.name == "sqlite":
        # SQLite can retain a one-row ANALYZE estimate after the catalog grows,
        # preferring a full link scan even for one Model. The composite primary
        # key is the covering index for this lookup; pin that access path.
        tag_links = (
            session.execute(
                text(
                    "SELECT model_id, tag_id FROM model_tags "
                    "INDEXED BY sqlite_autoindex_model_tags_1 "
                    "WHERE model_id IN :model_ids"
                ).bindparams(bindparam("model_ids", expanding=True)),
                {"model_ids": model_ids},
            )
            .tuples()
            .all()
        )
    else:
        tag_links = session.exec(
            select(ModelTagLink.model_id, ModelTagLink.tag_id).where(
                ModelTagLink.model_id.in_(model_ids)  # type: ignore[union-attr]
            )
        ).all()
    tags_by_model: dict[int, list[str]] = defaultdict(list)
    if tag_links:
        tag_ids = {tag_id for _, tag_id in tag_links}
        names_by_id = dict(
            session.exec(select(Tag.id, Tag.name).where(Tag.id.in_(tag_ids))).all()  # type: ignore[union-attr]
        )
        for model_id, tag_id in tag_links:
            if model_id is None or tag_id is None:
                raise ValueError("persisted_model_tag_link_missing_identity")
            tags_by_model[model_id].append(names_by_id[tag_id])
    return dict(tags_by_model)


# A library card shows its Model's active Design Version: its geometry, its
# recommended Revision and its slicer estimates. Other versions stay in the
# Model's history and never leak into the card. The page's active version ids
# are bound as a parameter rather than joined from ``models``: a join lets the
# planner scan the whole library through the active-version index.
_ACTIVE_FILES = File.design_version_id.in_(  # type: ignore[attr-defined]
    bindparam("version_ids", expanding=True)
)


@lru_cache(maxsize=1)
def _list_related_queries():
    """Immutable statement structure; each execution binds its page and reader.

    Results, permissions and ORM instances stay within the calling request.
    Reusing the statements also reuses SQLAlchemy's structural cache keys.
    """
    return (
        select(ModelStar.model_id).where(
            ModelStar.user_id == bindparam("user_id"),
            ModelStar.model_id.in_(bindparam("model_ids", expanding=True)),  # type: ignore[union-attr]
        ),
        select(
            File.model_id,
            func.count(File.id),
            # G-code a card can print: the active Design Version's only.
            func.sum(
                case(
                    (and_(File.file_type == FileType.GCODE, _ACTIVE_FILES), 1), else_=0
                )
            ),
        )
        .where(File.model_id.in_(bindparam("model_ids", expanding=True)), live(File))  # type: ignore[union-attr]
        .group_by(File.model_id),
        select(
            File.model_id,
            File.id,
            Metadata.bbox_x_mm,
            Metadata.bbox_y_mm,
            Metadata.bbox_z_mm,
        )
        .outerjoin(Metadata, Metadata.file_id == File.id)  # type: ignore[arg-type]
        .where(
            _ACTIVE_FILES,
            File.model_id.in_(bindparam("model_ids", expanding=True)),  # type: ignore[union-attr]
            File.file_type.in_(MESH_TYPES),  # type: ignore[attr-defined]
            live(File),
        )
        .order_by(File.model_id.asc(), File.version.desc()),
        select(File.model_id, File.revision_status, File.revision_label).where(
            _ACTIVE_FILES,
            File.model_id.in_(bindparam("model_ids", expanding=True)),  # type: ignore[union-attr]
            live(File),
            File.is_recommended == True,  # noqa: E712
        ),
        select(
            File.model_id,
            Printer.id,
            Printer.name,
            func.count(PrinterFile.id),
        )
        .join(PrinterFile, PrinterFile.file_id == File.id)
        .join(Printer, Printer.id == PrinterFile.printer_id)
        .where(
            File.model_id.in_(bindparam("model_ids", expanding=True)),  # type: ignore[union-attr]
            File.file_type == FileType.GCODE,
            live(File),
            live(Printer),
            PrinterFile.missing_since.is_(None),  # type: ignore[union-attr]
        )
        .group_by(File.model_id, Printer.id, Printer.name)
        .order_by(Printer.name.asc()),
        select(File.model_id, Metadata)
        .join(File, File.id == Metadata.file_id)
        .where(
            _ACTIVE_FILES,
            File.model_id.in_(bindparam("model_ids", expanding=True)),  # type: ignore[union-attr]
            File.file_type == FileType.GCODE,
            live(File),
        )
        .order_by(
            File.model_id.asc(),
            File.uploaded_at.desc(),
            File.id.desc(),  # type: ignore[attr-defined]
        ),
        select(
            PrintJob.model_id,
            func.sum(case((PrintJob.state == PrintJobState.COMPLETED, 1), else_=0)),
            func.sum(
                case(
                    (
                        PrintJob.state.in_(
                            [PrintJobState.COMPLETED, PrintJobState.FAILED]
                        ),
                        1,
                    ),
                    else_=0,
                )
            ),
            func.max(PrintJob.finished_at),
            func.avg(PrintJob.actual_duration_s),
            func.sum(PrintJob.cost),
        )
        .where(
            PrintJob.model_id.in_(bindparam("model_ids", expanding=True)),
            live(PrintJob),
        )  # type: ignore[union-attr]
        .group_by(PrintJob.model_id),
    )


def mesh_facts(
    session: Session, active_versions: dict[int, int | None]
) -> tuple[dict[int, int], dict[int, ModelBoundingBoxRead]]:
    """Each Model's newest mesh File and the extent its card shows.

    ``active_versions`` maps each Model to its active Design Version; only that
    version's meshes count. The extent is the newest mesh measured on all three
    axes. The library arrival read uses the same rule to fill a card measured
    after its page.
    """
    mesh_query = _list_related_queries()[2]
    mesh_file_ids: dict[int, int] = {}
    bounding_boxes: dict[int, ModelBoundingBoxRead] = {}
    for model_id, file_id, x_mm, y_mm, z_mm in session.exec(
        mesh_query, params=_page_parameters(active_versions)
    ).all():
        mesh_file_ids.setdefault(int(model_id), int(file_id))
        # Newest mesh first: the first one measured on all three axes wins.
        if x_mm is not None and y_mm is not None and z_mm is not None:
            bounding_boxes.setdefault(
                int(model_id),
                ModelBoundingBoxRead(x_mm=x_mm, y_mm=y_mm, z_mm=z_mm),
            )
    return mesh_file_ids, bounding_boxes


def _page_parameters(active_versions: dict[int, int | None]) -> dict[str, object]:
    return {
        "model_ids": list(active_versions),
        "version_ids": [v for v in active_versions.values() if v is not None],
    }


def _hydrate_list_rows(
    session: Session, user: User, rows: list[Model]
) -> list[ModelListItem]:
    """Compose one already-ordered Model page with bounded batch queries."""
    model_ids = [m.id for m in rows if m.id is not None]
    if not model_ids:
        return []
    (
        stars_query,
        counts_query,
        _mesh_query,
        recommended_query,
        presence_query,
        summaries_query,
        history_query,
    ) = _list_related_queries()
    active_versions = {
        m.id: m.active_design_version_id for m in rows if m.id is not None
    }
    parameters = {**_page_parameters(active_versions), "user_id": user.id}
    tags_by_model = _model_tag_names(session, model_ids)
    from .previews import summaries as preview_summaries

    previews = preview_summaries(session, rows)
    similarity = similarity_summaries(session, user, model_ids)
    starred_ids = set(session.exec(stars_query, params=parameters).all())

    file_counts: dict[int, int] = {}
    gcode_counts: dict[int, int] = {}
    for model_id, count, gcode in session.exec(counts_query, params=parameters).all():
        file_counts[int(model_id)] = int(count)
        gcode_counts[int(model_id)] = int(gcode or 0)

    mesh_file_ids, bounding_boxes = mesh_facts(session, active_versions)

    recommended: dict[int, tuple[FileRevisionStatus | None, str | None]] = {}
    for model_id, rev_status, rev_label in session.exec(
        recommended_query, params=parameters
    ).all():
        recommended.setdefault(int(model_id), (rev_status, rev_label))

    presence_by_model: dict[int, list[ModelPrinterPresenceRead]] = defaultdict(list)
    if user.is_superuser:
        for model_id, p_id, printer_name, file_count in session.exec(
            presence_query, params=parameters
        ).all():
            presence_by_model[int(model_id)].append(
                ModelPrinterPresenceRead(
                    printer_id=int(p_id),
                    printer_name=printer_name,
                    file_count=int(file_count or 0),
                )
            )

    summaries: dict[int, PrintSummaryRead] = {}
    for model_id, md in session.exec(summaries_query, params=parameters).all():
        if int(model_id) not in summaries:
            summaries[int(model_id)] = PrintSummaryRead(
                layer_height_mm=md.layer_height_mm,
                estimated_time_s=md.estimated_time_s,
                filament_weight_g=md.filament_weight_g,
                material_type=md.material_type,
                slicer_name=md.slicer_name,
            )

    for (
        model_id,
        completed,
        decided,
        last_printed,
        average_duration,
        total_cost,
    ) in session.exec(history_query, params=parameters).all():
        summary = summaries.setdefault(int(model_id), PrintSummaryRead())
        summary.success_rate = float(completed or 0) / int(decided) if decided else None
        summary.last_printed_at = ensure_utc(last_printed) if last_printed else None
        summary.average_duration_s = (
            float(average_duration) if average_duration is not None else None
        )
        summary.total_cost = float(total_cost) if total_cost is not None else None

    roles = rbac.effective_roles_for_collections(
        session, user, (m.collection_id for m in rows)
    )
    labels = collection_tree.collection_labels(
        session, user, (collection_name_for(m) for m in rows)
    )
    out: list[ModelListItem] = []
    for model in rows:
        assert model.id is not None
        rec_status, rec_label = recommended.get(model.id, (None, None))
        out.append(
            ModelListItem(
                previews=previews[model.id],
                edit_epoch=model.edit_epoch,
                edit_version=model.edit_version,
                id=model.id,
                similarity=similarity.get(model.id, {}),
                name=model.name,
                slug=model.slug,
                collection=collection_name_for(model),
                collection_id=model.collection_id,
                collection_label=labels.get(collection_name_for(model) or ""),
                source_url=model.source_url,
                effective_role=roles.get(model.collection_id),
                tags=sorted(tags_by_model.get(model.id, [])),
                thumbnail_url=thumb_url(model),
                file_count=int(file_counts.get(model.id, 0)),
                gcode_file_count=gcode_counts.get(model.id, 0),
                mesh_file_id=mesh_file_ids.get(model.id),
                bounding_box=bounding_boxes.get(model.id),
                printer_presence=presence_by_model.get(model.id, []),
                updated_at=model.updated_at,
                print_summary=summaries.get(model.id),
                recommended_revision_status=rec_status,
                recommended_revision_label=rec_label,
                starred=model.id in starred_ids,
            )
        )
    return out
