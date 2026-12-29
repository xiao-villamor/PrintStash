"""Files on a Bambu memory card outside the print cache, always read live.

They are not part of the printer's inventory: PrintStash neither uploads nor
starts them. A listing still gives each file the deletion tag the inventory
uses, so a file that changed since is never deleted.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from hashlib import sha256

from printstash_core.printers.bambu import BambuClient
from printstash_core.printers.bambu_storage import CardFile, CardFolder

from app.core.errors import ErrorKind, OperationError
from app.db.models import Printer


@dataclass(frozen=True)
class CardAccess:
    """The saved connection a listing was read with."""

    printer_id: int
    edit_epoch: str
    edit_version: int

    @classmethod
    def of(cls, printer: Printer) -> CardAccess:
        assert printer.id is not None
        return cls(printer.id, printer.edit_epoch, printer.edit_version)

    def deletion_etag(self, folder: CardFolder, file: CardFile) -> str:
        identity = (
            self.printer_id,
            self.edit_epoch,
            self.edit_version,
            folder.value,
            file.name,
            file.size,
            file.listed_at,
        )
        return f'"{sha256(json.dumps(identity).encode()).hexdigest()}"'


async def delete(
    client: BambuClient,
    access: CardAccess,
    folder: CardFolder,
    name: str,
    if_match: str | None,
) -> None:
    if if_match is None:
        raise OperationError(
            "edit_precondition_required", kind=ErrorKind.PRECONDITION_REQUIRED
        )
    deleted = await client.delete_from_folder(
        folder,
        name,
        matches=lambda file: access.deletion_etag(folder, file) == if_match,
    )
    if not deleted:
        raise OperationError("edit_conflict", kind=ErrorKind.PRECONDITION_FAILED)
