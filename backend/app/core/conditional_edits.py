"""Parse the ``If-Match`` precondition shared by every conditional edit contract.

An edit tag reads ``"<aggregate>-e<32 hex epoch>-v<version>"``. The aggregate
names one editable thing (``printer-4``, ``vault-config``), so a tag issued for
one aggregate never authorizes an edit of another.
"""

import re

from app.core.errors import ErrorKind, OperationError
from app.schemas.editing import EditContract, EditingBase, EditPrecondition

# Edit versions are stored as signed 64-bit integers.
_MAX_EDIT_VERSION = str(2**63 - 1)


def parse_if_match(
    aggregate: str, precondition: EditPrecondition
) -> EditingBase | None:
    """Return the client's editing base, or None for an unconditional legacy edit."""
    if (
        precondition.contract is not None
        and precondition.contract != EditContract.CONDITIONAL_V1.value
    ):
        raise OperationError("edit_contract_invalid")
    if precondition.if_match is None:
        if precondition.contract is not None:
            raise OperationError(
                "edit_precondition_required", kind=ErrorKind.PRECONDITION_REQUIRED
            )
        return None
    match = re.fullmatch(
        r'"' + re.escape(aggregate) + r'-e([0-9a-f]{32})-v([1-9][0-9]*)"',
        precondition.if_match,
    )
    if (
        match is None
        or len(match[2]) > len(_MAX_EDIT_VERSION)
        or (len(match[2]) == len(_MAX_EDIT_VERSION) and match[2] > _MAX_EDIT_VERSION)
    ):
        raise OperationError("edit_conflict", kind=ErrorKind.PRECONDITION_FAILED)
    return EditingBase(edit_epoch=match[1], edit_version=int(match[2]))
