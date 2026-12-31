"""Only the signed-in user can edit their own photo."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, UploadFile
from sqlmodel import Session, col, delete, select

from app.core.security import require_auth, require_user
from app.db.models import User, UserAvatar
from app.db.scopes import live
from app.db.session import get_session
from app.db.stored_ids import stored_id
from app.modules.identity import avatars

router = APIRouter(prefix="/auth", tags=["auth"])
Actor = Annotated[User, Depends(require_user)]
Database = Annotated[Session, Depends(get_session)]


@router.put("/me/avatar", status_code=204, dependencies=[Depends(require_auth)])
def upload_avatar(file: UploadFile, current_user: Actor, session: Database) -> None:
    data = file.file.read(avatars.MAX_BYTES + 1)
    if len(data) > avatars.MAX_BYTES:
        raise HTTPException(413, "avatar_too_large")
    try:
        photo = avatars.normalize(data)
    except avatars.InvalidAvatar as error:
        raise HTTPException(422, "invalid_avatar") from error
    avatars.replace_photo(session, stored_id(current_user), photo)


@router.delete("/me/avatar", status_code=204, dependencies=[Depends(require_auth)])
def remove_avatar(current_user: Actor, session: Database) -> None:
    session.exec(
        delete(UserAvatar).where(col(UserAvatar.user_id) == stored_id(current_user))
    )
    session.commit()


@router.get(
    "/avatars/{user_id}/{version}",
    response_class=Response,
    responses={200: {"content": {"image/webp": {}}}},
)
def read_avatar(
    user_id: int, version: str, current_user: Actor, session: Database
) -> Response:
    if user_id != current_user.id and not current_user.is_superuser:
        raise HTTPException(404, "avatar_not_found")
    photo = session.exec(
        select(UserAvatar.webp)
        .join(User, col(User.id) == UserAvatar.user_id)
        .where(UserAvatar.user_id == user_id, UserAvatar.version == version, live(User))
    ).first()
    if photo is None:
        raise HTTPException(404, "avatar_not_found")
    return Response(
        content=photo,
        media_type="image/webp",
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
