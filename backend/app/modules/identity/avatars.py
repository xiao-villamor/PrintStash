"""An account keeps only its current, metadata-free profile photo."""

import warnings
from io import BytesIO
from uuid import uuid4

from PIL import Image, ImageOps
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlmodel import Session

from app.db.models import UserAvatar

MAX_BYTES = 5 * 1024 * 1024
MAX_PIXELS = 16_000_000


class InvalidAvatar(ValueError):
    """The upload is not a supported still image."""


def normalize(data: bytes) -> bytes:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as image:
                if image.width * image.height > MAX_PIXELS or getattr(
                    image, "is_animated", False
                ):
                    raise InvalidAvatar
                square = ImageOps.fit(
                    ImageOps.exif_transpose(image).convert("RGBA"),
                    (192, 192),
                    method=Image.Resampling.LANCZOS,
                )
    except (
        OSError,
        ValueError,
        SyntaxError,
        Image.DecompressionBombWarning,
        Image.DecompressionBombError,
    ) as error:
        raise InvalidAvatar from error
    square.info.clear()
    output = BytesIO()
    square.save(output, format="WEBP", quality=85)
    return output.getvalue()


def replace_photo(session: Session, user_id: int, webp: bytes) -> None:
    insert = (
        postgres_insert
        if session.get_bind().dialect.name == "postgresql"
        else sqlite_insert
    )
    values = {"version": uuid4().hex, "webp": webp}
    statement = insert(UserAvatar).values(user_id=user_id, **values)
    session.exec(
        statement.on_conflict_do_update(index_elements=["user_id"], set_=values)
    )
    session.commit()
