"""Bed labels.

``router`` answers whoever scanned a label, rate-limited per address. Every handler
lets them in first, with an account if the label asks for one, and stays with that printer.
``admin_router`` is where the printer's administrators make and withdraw the label.
"""

from collections.abc import Generator
from contextlib import contextmanager
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response, status
from sqlmodel import Session

from app.api.admission import RequestLimit
from app.api.public_images import model_image_response
from app.core.security import (
    get_current_user,
    get_token_payload,
    require_auth,
    require_user,
)
from app.db.models import User
from app.db.session import get_session
from app.modules.printing import bed_labels
from app.modules.printing.expenses.money import INT64_MAX
from app.modules.storage.artifact_delivery import PRIVATE_NO_STORE
from app.schemas.bed_labels import (
    BedClear,
    BedClearReceipt,
    BedLabelRead,
    BedLabelWrite,
    BedRead,
)

router = APIRouter(
    prefix="/bed-labels/{token}",
    tags=["bed labels"],
    dependencies=[Depends(RequestLimit("bed-label", 600))],
)
admin_router = APIRouter(
    prefix="/printers/{printer_id}/bed-label",
    tags=["bed labels"],
    dependencies=[Depends(require_auth)],
)
StoredID = Annotated[int, Path(gt=0, le=INT64_MAX)]
SessionDep = Annotated[Session, Depends(get_session)]
UserDep = Annotated[User, Depends(require_user)]


def _writer(
    user: Annotated[User | None, Depends(get_current_user)],
    payload: Annotated[dict | None, Depends(get_token_payload)],
) -> User | None:
    """The account behind the request, unless its credential may only read."""
    writes = payload is not None and payload.get("scope") in {"write", "admin"}
    return user if writes else None


Writer = Annotated[User | None, Depends(_writer)]


@contextmanager
def _asking_for_an_account() -> Generator[None]:
    try:
        yield
    except bed_labels.SignInRequired:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="not_authenticated"
        ) from None


def _visit(token: str, session: SessionDep, user: Writer) -> bed_labels.Visit:
    with _asking_for_an_account():
        return bed_labels.visit(session, token, user)


Visitor = Annotated[bed_labels.Visit, Depends(_visit)]


@router.get("", summary="The bed of the printer whose label was scanned")
def read_bed(visitor: Visitor, session: SessionDep, response: Response) -> BedRead:
    response.headers["Cache-Control"] = PRIVATE_NO_STORE
    return bed_labels.describe(session, visitor)


@router.get("/prints/{job_id}/image", summary="Picture of a print the label shows")
def read_bed_print_image(
    job_id: StoredID, visitor: Visitor, request: Request, session: SessionDep
) -> Response:
    model = bed_labels.pictured(session, visitor, job_id)
    return model_image_response(model, model.thumbnail_file_id, request)


@router.get(
    "/prints/{job_id}/finish-photo",
    response_class=Response,
    summary="Finish photo of a print still on the bed",
)
def read_finish_photo(
    job_id: StoredID, visitor: Visitor, session: SessionDep
) -> Response:
    photo = bed_labels.finish_photo(session, visitor, job_id)
    return Response(
        photo.data,
        media_type=photo.media_type,
        headers={
            "Cache-Control": PRIVATE_NO_STORE,
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post(
    "/clear",
    dependencies=[Depends(RequestLimit("bed-label-clear", 30))],
    summary="Say that the bed is clear, and how each print came out",
)
def clear_bed(
    token: str, payload: BedClear, user: Writer, session: SessionDep
) -> BedClearReceipt:
    with _asking_for_an_account():
        return BedClearReceipt(
            confirmed=bed_labels.clear(session, token, user, payload.prints)
        )


@admin_router.get("", summary="Read the label of a printer")
def read_bed_label(
    printer_id: StoredID, user: UserDep, session: SessionDep
) -> BedLabelRead | None:
    return bed_labels.read(session, user, printer_id)


@admin_router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    summary="Make a new label. The previous one stops working",
)
def create_bed_label(
    printer_id: StoredID, payload: BedLabelWrite, user: UserDep, session: SessionDep
) -> BedLabelRead:
    return bed_labels.issue(session, user, printer_id, payload)


@admin_router.patch("", summary="Change who may use the label that is printed")
def change_bed_label(
    printer_id: StoredID, payload: BedLabelWrite, user: UserDep, session: SessionDep
) -> BedLabelRead:
    return bed_labels.set_access(session, user, printer_id, payload)


@admin_router.delete(
    "",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Stop the label of a printer from working",
)
def remove_bed_label(printer_id: StoredID, user: UserDep, session: SessionDep) -> None:
    bed_labels.withdraw(session, user, printer_id)
