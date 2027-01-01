"""Administrative exclusions can address only operator-installed slicers."""

from typing import Annotated

from fastapi import APIRouter, Depends, Response
from sqlmodel import Session

from app.api.edit_preconditions import edit_precondition
from app.core.security import require_auth, require_superuser
from app.db.models import User
from app.db.session import get_session
from app.modules.slicing import engine_settings
from app.modules.storage.artifact_delivery import PRIVATE_NO_STORE
from app.schemas.editing import EditPrecondition
from app.schemas.slicing import Identifier

router = APIRouter(prefix="/slicing/settings", tags=["slicing"])
Admin = Annotated[User, Depends(require_superuser)]
SessionDep = Annotated[Session, Depends(get_session)]


def _receipt(
    response: Response, view: engine_settings.EngineSettings
) -> engine_settings.EngineSettings:
    response.headers["ETag"] = view.etag()
    response.headers["Cache-Control"] = PRIVATE_NO_STORE
    return view


@router.get("")
def read_slicing_settings(
    response: Response, session: SessionDep, _: Admin
) -> engine_settings.EngineSettings:
    return _receipt(response, engine_settings.read(session))


@router.put("/{engine_id}", dependencies=[Depends(require_auth)])
def set_slicing_engine(
    engine_id: Identifier,
    switch: engine_settings.EngineSwitch,
    response: Response,
    session: SessionDep,
    actor: Admin,
    condition: Annotated[EditPrecondition, Depends(edit_precondition)],
) -> engine_settings.EngineSettings:
    return _receipt(
        response, engine_settings.update(session, actor, engine_id, switch, condition)
    )
