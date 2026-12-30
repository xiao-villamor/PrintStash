"""The rows of the synthetic vault a campaign runs against.

Identifiers follow one convention, so a request that names 1 to 4 always reaches
something: 1 is shared with the viewer and the operator, 2 is hidden from both,
3 is shared with the operator alone, and 4 is hidden and in the Trash. Every
hidden row carries ``HIDDEN`` in its text, which no answer to them may contain.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from sqlmodel import Session

from app.core.time import utcnow
from app.db import models as m
from app.modules.storage.storage_backend.runtime import get_bound_backend
from tests import factories as f
from tests.factories.inference import build_inference_endpoint

HIDDEN = "HIDDENCANARY"
MALFORMED_ADDRESS = "http://printer.invalid:71z5"
WELL_FORMED_ADDRESS = "http://printer.invalid:7125"
FOLDER_NAME = "folder-" + "d" * 93

_STL = (
    b"solid part\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 10 0 0\n"
    b"vertex 0 10 0\nendloop\nendfacet\nendsolid part\n"
)


@dataclass(frozen=True)
class Identity:
    """Who a role is: its request headers and its row."""

    headers: dict[str, str]
    user_id: int | None


def share_token(index: int) -> str:
    return f"share-token-{index}-{'x' * 30}"


def build_rows(session: Session, folder: Path) -> dict[str, Identity]:
    f.build_system_config(session)
    administrator = f.build_user(session, "root-admin", superuser=True)
    viewer = f.build_user(session, "viewer")
    operator = f.build_user(session, "operator")
    other = f.build_user(
        session, f"{HIDDEN}-other", email=f"{HIDDEN.lower()}@example.test"
    )
    people = (administrator, viewer, operator, other)

    collections = [
        f.build_collection(session, "Shared"),
        f.build_collection(session, f"{HIDDEN} shelf"),
        f.build_collection(session, "Workshop"),
        f.build_collection(session, f"{HIDDEN} old shelf", trashed=True),
    ]
    f.grant_collection_role(session, viewer, collections[0], m.CollectionRole.VIEW)
    for collection in (collections[0], collections[2]):
        f.grant_collection_role(session, operator, collection, m.CollectionRole.EDIT)
    models, files = _library(session, collections)
    printers, jobs = _fleet(session, files)
    f.grant_printer_role(session, viewer, printers[0], m.PrinterRole.VIEW)
    for printer in (printers[0], printers[2]):
        f.grant_printer_role(session, operator, printer, m.PrinterRole.CONTROL)
    _builds(session, collections, models, jobs)
    _published(session, collections, models, files)
    _requested(session, administrator, collections[0], models[0])
    _owned(session, people)
    _administration(session, administrator, collections, models, folder)

    deep = collections[0]
    for _ in range(6):
        deep = f.build_collection(session, FOLDER_NAME, parent=deep)
    f.build_model(session, "Buried bracket", collection=deep)
    session.commit()
    return {
        "anonymous": Identity({}, None),
        "viewer": Identity(f.bearer(viewer), viewer.id),
        "operator": Identity(f.bearer(operator), operator.id),
        "administrator": Identity(f.bearer(administrator), administrator.id),
    }


def _named(*names: str) -> list[str]:
    shared, hidden, workshop, trashed = names
    return [shared, f"{HIDDEN} {hidden}", workshop, f"{HIDDEN} {trashed}"]


def _library(
    session: Session, collections: list[m.Collection]
) -> tuple[list[m.Model], list[m.File]]:
    names = _named("Shared bracket", "bracket", "Workshop bracket", "old bracket")
    homes = [collections[0], collections[1], collections[2], collections[1]]
    models = [
        f.build_model(
            session,
            name,
            collection=home,
            trashed=index == 3,
            description=f"{name} description",
        )
        for index, (name, home) in enumerate(zip(names, homes, strict=True))
    ]
    backend = get_bound_backend()
    files = []
    for index, model in enumerate(models):
        state = {"deleted_at": utcnow()} if index == 3 else {}
        artifact = f.build_stored_file(
            session,
            backend,
            model,
            filename=f"{model.name}.gcode",
            file_type=m.FileType.GCODE,
            data=b"G28\nG1 X10 Y10 E1\n; %d\n" % index,
            recommended=True,
            revision_status=m.FileRevisionStatus.KNOWN_GOOD,
            **state,
        )
        f.build_metadata(
            session,
            artifact,
            material_type="PLA",
            estimated_time_s=600,
            filament_weight_g=12.5,
        )
        files.append(artifact)
    for index, model in enumerate(models):
        files.append(
            f.build_stored_file(
                session,
                backend,
                model,
                filename=f"{model.name}.stl",
                file_type=m.FileType.STL,
                data=_STL + b" " * index,
            )
        )
    for index, name in enumerate(("plain", "structural", "workshop")):
        f.tag_model(session, models[index], f.build_tag(session, name))
    return models, files


def _fleet(
    session: Session, files: list[m.File]
) -> tuple[list[m.Printer], list[m.PrintJob]]:
    names = _named("Shared printer", "printer", "Workshop printer", "old printer")
    printers = [
        f.build_printer(
            session,
            name,
            trashed=index == 3,
            moonraker_url=MALFORMED_ADDRESS if index == 2 else WELL_FORMED_ADDRESS,
        )
        for index, name in enumerate(names)
    ]
    jobs = [
        f.build_print_job(
            session, files[index], printer=printers[index], queue_position=index
        )
        for index in range(3)
    ]
    jobs.append(
        f.build_print_job(
            session,
            files[1],
            printer=printers[1],
            state=m.PrintJobState.COMPLETED,
            started_at=utcnow() - timedelta(hours=2),
            finished_at=utcnow() - timedelta(hours=1),
        )
    )
    f.build_printer_bed_label(session, printers[0], token=share_token(6))
    for index, printer in enumerate(printers[:3]):
        f.build_printer_file(session, printer, file=files[index])
        f.build_printer_maintenance_window(session, printer)
        f.build_printer_maintenance_log(
            session, printer, note=HIDDEN if index == 1 else "Belt tension"
        )
        f.build_printer_tool(session, printer)
        f.build_material_slot(session, printer)
    return printers, jobs


def _builds(
    session: Session,
    collections: list[m.Collection],
    models: list[m.Model],
    jobs: list[m.PrintJob],
) -> None:
    names = _named("Shared set", "set", "Workshop set", "old set")
    homes = [collections[0], collections[1], collections[2], collections[1]]
    for index, (name, home) in enumerate(zip(names, homes, strict=True)):
        multipart = f.build_multipart_model(
            session, name, collection=home, trashed=index == 3
        )
        if index == 3:
            continue
        f.build_multipart_part(session, multipart, f"{name} leg")
        build = f.build_multipart_build(session, multipart)
        part = f.build_multipart_build_part(session, build, models[index])
        f.build_multipart_build_attempt(session, part, jobs[index])


def _published(
    session: Session,
    collections: list[m.Collection],
    models: list[m.Model],
    files: list[m.File],
) -> None:
    names = _named("Shared notes", "notes", "Workshop notes", "old notes")
    for index, name in enumerate(names):
        f.build_document(
            session,
            name,
            collection_id=collections[1 if index == 3 else index].id,
            body=f"# {name}\n",
            trashed=index == 3,
        )
    for index, model in enumerate(models[:3]):
        f.build_share_link(session, model, token=share_token(index + 1))
        source = f.build_provenance_source(
            session, model, source_item_id=str(1000 + index)
        )
        f.build_capture(session, source)
        f.build_artifact_link(session, files[index], source)
        f.build_filament_profile(session, f"Filament {index}")
        f.build_printer_profile(session, f"Profile {index}")


def _requested(
    session: Session, creator: m.User, shelf: m.Collection, model: m.Model
) -> None:
    """A shared Collection and a request made through it, each behind its token."""
    link = f.build_collection_share_link(
        session,
        shelf,
        creator,
        token=share_token(4),
        allow_download=True,
        allow_requests=True,
    )
    f.build_print_request(session, link, model, token=share_token(5))


def _owned(session: Session, people: tuple[m.User, ...]) -> None:
    """One of each personal record per person, so another's is always at hand."""
    for person in people:
        item = f.build_inbox_item(session, person, title=f"{person.username} import")
        f.build_capture_slot(session, item)
        f.build_artifact_upload(session, person)
        f.build_job(session, owner=person, subject=f"test/{person.username}")
        f.build_ingest_request(session, person)


def _administration(
    session: Session,
    administrator: m.User,
    collections: list[m.Collection],
    models: list[m.Model],
    folder: Path,
) -> None:
    for index in range(2):
        root = folder / f"library-{index}"
        root.mkdir(exist_ok=True)
        library = f.build_external_library(session, root, name=f"{HIDDEN} nas {index}")
        f.build_source_archive(
            session, library, f"archive-{index}.zip", collection=collections[index]
        )
        audit = f.build_audit_run(session, administrator)
        f.build_audit_finding(session, audit)
        f.build_backup_destination_result(session, f.build_backup_run(session))
        f.build_storage_connection(session, f"{HIDDEN} connection {index}")
        build_inference_endpoint(session, name=f"{HIDDEN} endpoint {index}")
        f.build_similarity_run(session, administrator, active=False)
        f.build_notification_channel(
            session,
            name=f"{HIDDEN} channel {index}",
            config_json=json.dumps({"url": f"https://hooks.invalid/{HIDDEN}"}),
        )
    f.build_similarity_candidate(session, models[0], models[1])
    f.build_similarity_candidate(session, models[0], models[2])
