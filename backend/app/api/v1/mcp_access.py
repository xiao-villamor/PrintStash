"""Administrator control over whether assistants can connect to this vault."""

from fastapi import APIRouter, Depends, Response
from sqlmodel import Session

from app.api.edit_preconditions import edit_precondition
from app.core.security import require_superuser
from app.db.models import User
from app.db.session import get_session
from app.modules.administration import config_edits, mcp_access
from app.modules.administration.mcp_access import McpAccessRead, McpAccessUpdate
from app.schemas.editing import EditPrecondition

router = APIRouter(
    prefix="/config/mcp/access",
    tags=["config"],
    dependencies=[Depends(require_superuser)],
)


@router.get(
    "",
    response_model=McpAccessRead,
    summary="Read whether assistants can connect and the saved address",
)
def read_mcp_access(response: Response, session: Session = Depends(get_session)):
    result = mcp_access.read_access(session)
    response.headers["ETag"] = config_edits.etag(result)
    return result


@router.put(
    "",
    response_model=McpAccessRead,
    summary="Let assistants connect at an address, or turn them off",
)
def update_mcp_access(
    body: McpAccessUpdate,
    response: Response,
    session: Session = Depends(get_session),
    actor: User = Depends(require_superuser),
    precondition: EditPrecondition = Depends(edit_precondition),
):
    result = mcp_access.update_access(
        session, body, actor=actor, base=config_edits.expected_base(precondition)
    )
    response.headers["ETag"] = config_edits.etag(result)
    return result
