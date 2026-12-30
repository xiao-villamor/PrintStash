"""Pictures of a Model for a reader without an account."""

from fastapi import HTTPException, Request, Response

from app.api.v1.files import thumbnail_response
from app.db.models import Model
from app.modules.library import model_covers
from app.modules.storage.artifact_delivery import PRIVATE_NO_STORE, DeliveryPurpose


def model_image_response(
    model: Model, file_id: int | None, request: Request
) -> Response:
    """The Model's own cover, or the thumbnail of *file_id*. Authorise first."""
    if model.cover_filename is not None:
        from app.modules.media.thumbnail import PhotoSize, to_photo_webp

        return Response(
            content=to_photo_webp(
                model_covers.content(model), size=PhotoSize.THUMBNAIL
            ).data,
            media_type="image/webp",
            headers={
                "Cache-Control": PRIVATE_NO_STORE,
                "X-Content-Type-Options": "nosniff",
            },
        )
    if file_id is None:
        raise HTTPException(status_code=404, detail="not_found")
    return thumbnail_response(
        file_id,
        request,
        thumbnail_path=model.thumbnail_path,
        purpose=DeliveryPurpose.PUBLIC_SHARE,
        stem="thumbnail",
    )
