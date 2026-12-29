"""Opaque references of a shared Collection.

A reference replaces a database id in every public URL. It opens only in the link
and for the kind of thing it was made for, a changed one never opens, and its
length does not tell how large the id is.
"""

from __future__ import annotations

import pytest

from app.core.config import _overlay
from app.core.errors import ErrorKind, OperationError
from app.modules.sharing.references import LinkReferences, ReferenceKind


class TestLinkReferences:
    def test_opens_what_it_sealed(self) -> None:
        references = LinkReferences(1)

        sealed = references.seal(ReferenceKind.MODEL, 42)

        assert references.open(ReferenceKind.MODEL, sealed) == 42

    def test_gives_one_name_to_one_thing(self) -> None:
        first = LinkReferences(1).seal(ReferenceKind.MODEL, 42)

        assert LinkReferences(1).seal(ReferenceKind.MODEL, 42) == first

    def test_opens_a_list_position(self) -> None:
        references = LinkReferences(1)

        cursor = references.seal_position("größe", 7)

        assert references.open_position(cursor) == ("größe", 7)

    def test_hides_the_size_of_the_id(self) -> None:
        references = LinkReferences(1)

        assert len(references.seal(ReferenceKind.FILE, 1)) == len(
            references.seal(ReferenceKind.FILE, 2**40)
        )

    def test_does_not_open_in_another_link(self) -> None:
        sealed = LinkReferences(1).seal(ReferenceKind.MODEL, 42)

        with pytest.raises(OperationError) as refused:
            LinkReferences(2).open(ReferenceKind.MODEL, sealed)

        assert refused.value.kind is ErrorKind.NOT_FOUND

    def test_does_not_open_as_another_kind(self) -> None:
        references = LinkReferences(1)
        sealed = references.seal(ReferenceKind.MODEL, 42)

        with pytest.raises(OperationError):
            references.open(ReferenceKind.FILE, sealed)

    def test_does_not_open_after_the_secret_changed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sealed = LinkReferences(1).seal(ReferenceKind.MODEL, 42)
        monkeypatch.setitem(_overlay, "jwt_secret", "another-secret-for-this-test")

        with pytest.raises(OperationError):
            LinkReferences(1).open(ReferenceKind.MODEL, sealed)

    @pytest.mark.parametrize("reference", ["", "42", "é", "A" * 24, "A" * 5000, "=="])
    def test_refuses_anything_it_did_not_seal(self, reference: str) -> None:
        with pytest.raises(OperationError) as refused:
            LinkReferences(1).open(ReferenceKind.MODEL, reference)

        assert refused.value.code == "not_found"
