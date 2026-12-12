"""HTTP preconditions for the supported first-party metadata edit contract."""

from typing import Annotated

from fastapi import Header

from app.core.config import settings
from app.schemas.editing import EditContract, EditPrecondition


def edit_precondition(
    if_match: Annotated[
        str | None,
        Header(description="Strong aggregate ETag from the detail response."),
    ] = None,
    contract: Annotated[
        str | None,
        Header(
            alias="X-PrintStash-Edit-Contract",
            description=(
                "Replicas always require If-Match."
                if settings.api_surface == "stateless"
                else "conditional-v1 requires If-Match. Omission retains unprotected legacy compatibility."
            ),
        ),
    ] = None,
) -> EditPrecondition:
    if settings.api_surface == "stateless" and contract is None:
        contract = EditContract.CONDITIONAL_V1.value
    return EditPrecondition(if_match=if_match, contract=contract)
