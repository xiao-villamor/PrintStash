"""Where uploaded bytes may go when the library already holds them.

The bytes of an upload are not consent to change whatever Model they match. This
module answers which Models hold a digest, only among those the uploader may edit,
and turns that into one decision:

* a live match is reused as it is, without another File;
* a match in the Trash is refused until the uploader confirms its restoration;
* a sender that cannot answer (a slicer) gets a Model of its own instead;
* a Model the uploader may not edit is never named: the upload becomes a Model of
  its own, exactly as if the other one did not exist.

Only an explicit confirmation adds tags, brings something back from the Trash or
fills a Model whose own file is gone.
"""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import assert_never

from sqlalchemy import or_
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.db.models import (
    SENTINEL_MODEL_HASH,
    CollectionRole,
    DesignSourceHash,
    DesignVersion,
    File,
    FileType,
    Model,
    User,
)
from app.db.scopes import live
from app.db.scopes import trashed as in_trash
from app.db.stored_ids import stored_id
from app.modules.identity import rbac
from app.modules.library import design_versions, trash
from app.modules.library.collection_tree import collection_labels
from app.modules.library.restore_destination import restore_destination
from app.schemas.ingest import KnownFileRead, KnownFileState

_DIGEST_LOCKS = tuple(threading.RLock() for _ in range(256))


class DistinctWithin(StrEnum):
    """Where one live File may hold these bytes only once."""

    MODEL = "model"
    DESIGN_VERSION = "design_version"


class TrashedMatch(StrEnum):
    """What a match in the Trash does to an upload nobody confirmed."""

    REFUSE = "refuse"
    IGNORE = "ignore"


class BytesAlreadyPresent(OperationError):
    """The destination already holds a live File with these bytes."""

    def __init__(self, file: File) -> None:
        super().__init__("artifact_duplicate", kind=ErrorKind.CONFLICT)
        self.model_id = file.model_id
        self.file_id = stored_id(file)


@dataclass(frozen=True)
class Confirmation:
    """The existing Model a person agreed to use, and whether to restore it."""

    model_id: int
    restore: bool = False


def confirmation_of(options: Mapping[str, object]) -> Confirmation | None:
    """The confirmation an accepted upload stored with its other options."""
    model_id = options.get("existing_model_id")
    if model_id is None:
        return None
    if type(model_id) is not int:
        raise ValueError("existing_model_id_invalid")
    return Confirmation(model_id, restore=options.get("restore_existing") is True)


@dataclass(frozen=True)
class ReuseFile:
    """The bytes are already there: nothing is stored.

    ``homeless`` marks a Model restored from a collection that no longer exists:
    only then does the upload's own collection become its home.
    """

    model: Model
    file: File
    homeless: bool = False


@dataclass(frozen=True)
class JoinModel:
    """An existing Model that receives the bytes as a File of ``identity``.

    ``design_version_id`` names the version when a File, not the identity, proves it.
    """

    model: Model
    identity: str
    design_version_id: int | None = None


@dataclass(frozen=True)
class NewModel:
    """No editable Model holds the bytes: one is created under ``identity``."""

    identity: str


Placement = ReuseFile | JoinModel | NewModel


@dataclass(frozen=True)
class _Match:
    model: Model
    file: File | None
    state: KnownFileState


_PREFERENCE = {state: rank for rank, state in enumerate(KnownFileState)}


def digest_lock(sha256: str) -> threading.RLock:
    """Serialize uploads of the same bytes, so the second one sees the first."""
    return _DIGEST_LOCKS[int(sha256[:2], 16)]


def _may_edit(session: Session, actor: User | None, model: Model) -> bool:
    if actor is None:
        return True
    home_id = restore_destination(session, model)
    return rbac.role_allows(
        rbac.effective_collection_role(session, actor, home_id), CollectionRole.EDIT
    )


def _state(model: Model, file: File) -> KnownFileState:
    if model.deleted_at is not None:
        return KnownFileState.MODEL_TRASHED
    if file.deleted_at is not None:
        return KnownFileState.FILE_TRASHED
    return KnownFileState.LIVE


def _matches(session: Session, actor: User | None, sha256: str) -> list[_Match]:
    """The editable Models holding *sha256*, the best one first."""
    held = session.exec(
        select(Model, File)
        .join(File, col(File.model_id) == col(Model.id))
        .where(
            File.sha256 == sha256,
            Model.hash != SENTINEL_MODEL_HASH,
            col(Model.purge_token).is_(None),
            col(File.purge_token).is_(None),
        )
        .order_by(col(File.id))
    ).all()
    matches = [_Match(model, file, _state(model, file)) for model, file in held]
    owner = design_versions.model_for_source(session, sha256)
    if (
        owner is not None
        and owner.deleted_at is None
        and owner.purge_token is None
        and all(match.model.id != owner.id for match in matches)
    ):
        matches.append(_Match(owner, None, KnownFileState.FILE_MISSING))
    allowed = [match for match in matches if _may_edit(session, actor, match.model)]
    return sorted(allowed, key=lambda match: _PREFERENCE[match.state])


def _never_received_a_file(session: Session, model: Model) -> bool:
    """Whether an interrupted upload created *model* and stopped before its File."""
    return (
        session.exec(
            select(DesignVersion.id).where(DesignVersion.model_id == model.id).limit(1)
        ).first()
        is None
        and session.exec(
            select(File.id).where(File.model_id == model.id).limit(1)
        ).first()
        is None
    )


def _free_identity(session: Session, wanted: str, ingestion_key: str) -> str:
    """*wanted*, or an unrelated digest when some Model already owns it.

    The replacement derives from the ingestion key: an upload that restarts finds
    the Model it had created.
    """
    if (
        session.get(DesignSourceHash, wanted) is None
        and session.exec(select(Model.id).where(Model.hash == wanted)).first() is None
    ):
        return wanted
    return hashlib.sha256(f"own-copy-v1:{ingestion_key}:{wanted}".encode()).hexdigest()


def _create(session: Session, wanted: str, ingestion_key: str) -> Placement:
    identity = _free_identity(session, wanted, ingestion_key)
    interrupted = (
        None
        if identity == wanted
        else design_versions.model_for_source(session, identity)
    )
    if interrupted is not None and _never_received_a_file(session, interrupted):
        return JoinModel(interrupted, identity)
    return NewModel(identity)


def _in_trash() -> OperationError:
    return OperationError("upload_in_trash", kind=ErrorKind.CONFLICT)


def _restored(session: Session, match: _Match) -> ReuseFile:
    model, file = match.model, match.file
    assert file is not None
    homeless = (
        model.collection_id is not None and restore_destination(session, model) is None
    )
    if model.deleted_at is not None:
        trash.restore_model(session, model)
    if file.deleted_at is not None:
        if file.file_type == FileType.GCODE:
            trash.restore_resource(session, file)
        else:
            trash.restore_source_file(session, model, file)
    return ReuseFile(model, file, homeless)


def _confirmed(
    session: Session, actor: User | None, sha256: str, confirmation: Confirmation
) -> Placement:
    match = next(
        (
            match
            for match in _matches(session, actor, sha256)
            if match.model.id == confirmation.model_id
        ),
        None,
    )
    if match is None:
        raise OperationError("upload_destination_changed", kind=ErrorKind.CONFLICT)
    match match.state:
        case KnownFileState.LIVE:
            assert match.file is not None
            return ReuseFile(match.model, match.file)
        case KnownFileState.FILE_TRASHED | KnownFileState.MODEL_TRASHED:
            if not confirmation.restore:
                raise _in_trash()
            return _restored(session, match)
        case KnownFileState.FILE_MISSING:
            return JoinModel(match.model, sha256)
        case _:
            assert_never(match.state)


def place(
    session: Session,
    actor: User | None,
    *,
    sha256: str,
    ingestion_key: str,
    confirmation: Confirmation | None = None,
    trashed: TrashedMatch = TrashedMatch.REFUSE,
) -> Placement:
    """Decide what an upload of *sha256* does; restores only what was confirmed."""
    if confirmation is not None:
        return _confirmed(session, actor, sha256, confirmation)
    for match in _matches(session, actor, sha256):
        match match.state:
            case KnownFileState.LIVE:
                assert match.file is not None
                return ReuseFile(match.model, match.file)
            case KnownFileState.FILE_TRASHED | KnownFileState.MODEL_TRASHED:
                if trashed is TrashedMatch.REFUSE:
                    raise _in_trash()
            case KnownFileState.FILE_MISSING:
                if _never_received_a_file(session, match.model):
                    return JoinModel(match.model, sha256)
            case _:
                assert_never(match.state)
    return _create(session, sha256, ingestion_key)


def place_beside_source(
    session: Session,
    actor: User | None,
    *,
    source_sha256: str,
    ingestion_key: str,
    trashed: TrashedMatch = TrashedMatch.REFUSE,
) -> Placement:
    """Decide where bytes go that name the source digest they were made from.

    Naming a source is an explicit destination when the actor may edit its Model.
    When they may not, a copy of the source they own is the destination instead.
    """
    owner = design_versions.model_for_source(session, source_sha256)
    editable = owner is not None and _may_edit(session, actor, owner)
    if owner is not None and editable and owner.deleted_at is None:
        return JoinModel(owner, source_sha256)
    copies = _matches(session, actor, source_sha256)
    for copy in copies:
        if copy.file is not None and copy.model.deleted_at is None:
            return JoinModel(copy.model, copy.model.hash, copy.file.design_version_id)
    if (editable or copies) and trashed is TrashedMatch.REFUSE:
        raise _in_trash()
    return _create(session, source_sha256, ingestion_key)


def version_holding(session: Session, model_id: int, sha256: str) -> int | None:
    """The Design Version of the live File of *model_id* that holds *sha256*."""
    return session.exec(
        select(File.design_version_id)
        .where(File.model_id == model_id, File.sha256 == sha256, live(File))
        .order_by(col(File.id))
        .limit(1)
    ).first()


def refuse_present_bytes(
    session: Session,
    *,
    model_id: int,
    design_version_id: int | None,
    sha256: str,
    within: DistinctWithin,
) -> None:
    """Raise when a live File of the destination already holds *sha256*."""
    statement = select(File).where(
        File.model_id == model_id, File.sha256 == sha256, live(File)
    )
    if within is DistinctWithin.DESIGN_VERSION:
        statement = statement.where(File.design_version_id == design_version_id)
    present = session.exec(statement.order_by(col(File.id)).limit(1)).first()
    if present is not None:
        raise BytesAlreadyPresent(present)


_DIGESTS_PER_QUERY = 500


def trashed(
    session: Session, actor: User, digests: Sequence[str]
) -> list[KnownFileRead]:
    """The digests whose best match, one *actor* may edit, is in the Trash."""
    wanted = list(dict.fromkeys(digests))
    suspects: set[str] = set()
    for start in range(0, len(wanted), _DIGESTS_PER_QUERY):
        suspects.update(
            digest
            for digest in session.exec(
                select(File.sha256)
                .join(Model, col(File.model_id) == col(Model.id))
                .where(
                    col(File.sha256).in_(wanted[start : start + _DIGESTS_PER_QUERY]),
                    or_(in_trash(File), in_trash(Model)),
                )
            ).all()
            if digest is not None
        )
    matches = describe(session, actor, [item for item in wanted if item in suspects])
    return [
        match
        for match in matches
        if match.state in (KnownFileState.FILE_TRASHED, KnownFileState.MODEL_TRASHED)
    ]


def describe(
    session: Session, actor: User, digests: Sequence[str]
) -> list[KnownFileRead]:
    """The best match of each digest, for the uploader to confirm or cancel."""
    best = {
        digest: matches[0]
        for digest in dict.fromkeys(digests)
        if (matches := _matches(session, actor, digest))
    }
    homes = {
        digest: match.model.collection_rel.path
        for digest, match in best.items()
        if match.model.collection_rel is not None
    }
    labels = collection_labels(session, actor, homes.values())
    return [
        KnownFileRead(
            sha256=digest,
            state=match.state,
            model_id=stored_id(match.model),
            model_name=match.model.name,
            collection_label=labels.get(homes.get(digest, "")),
            original_filename=None
            if match.file is None
            else match.file.original_filename,
        )
        for digest, match in best.items()
    ]
