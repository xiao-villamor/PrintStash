"""Backup and audit must retain saved collection images even in the trash."""

import pytest
from pydantic import ValidationError

from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_utils import OwnedBlob, ownership_snapshot


class TestOwnershipSnapshot:
    @pytest.mark.parametrize("trashed", [False, True], ids=["live", "trash"])
    def test_retains_the_saved_image_key(self, db_session, make_collection, trashed):
        name = "a" * 64 + ".webp"
        folder = make_collection(
            cover_selection={"kind": "image", "filename": name}, trashed=trashed
        )
        backend = get_backend()

        snapshot = ownership_snapshot(db_session, discover=False, backend=backend)

        assert snapshot.embedded == [
            OwnedBlob(
                key=backend.collection_image_key(folder.id, name),
                resource_type="collection_image",
                resource_id=folder.id,
                display_name=name,
            )
        ]

    @pytest.mark.parametrize(
        "selection",
        [None, {"kind": "models", "model_ids": [1]}],
        ids=["absent", "models"],
    )
    def test_claims_no_image_for_non_image_covers(
        self, db_session, make_collection, selection
    ):
        make_collection(cover_selection=selection)

        snapshot = ownership_snapshot(db_session, discover=False)

        assert snapshot.embedded == []

    def test_rejects_a_malformed_saved_image(self, db_session, make_collection):
        make_collection(cover_selection={"kind": "image", "filename": "../bad.png"})

        with pytest.raises(ValidationError):
            ownership_snapshot(db_session, discover=False)
