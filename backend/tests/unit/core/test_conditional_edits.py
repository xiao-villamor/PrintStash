"""``parse_if_match`` is the one If-Match parser behind every conditional edit.

Printers, profiles, browser devices, storage connections, library sources,
notifications and the settings singletons each carried a private copy; they now
share this one, so its contract is pinned here once.
"""

from __future__ import annotations

import pytest

from app.core.conditional_edits import parse_if_match
from app.core.errors import ErrorKind, OperationError
from app.schemas.editing import EditingBase, EditPrecondition

EPOCH = "0123456789abcdef0123456789abcdef"
MAX_VERSION = 2**63 - 1


def _tag(aggregate: str, version: int | str = 3, epoch: str = EPOCH) -> str:
    return f'"{aggregate}-e{epoch}-v{version}"'


def _fails(aggregate: str, precondition: EditPrecondition) -> OperationError:
    with pytest.raises(OperationError) as raised:
        parse_if_match(aggregate, precondition)
    return raised.value


class TestParseIfMatch:
    def test_returns_the_editing_base_named_by_the_tag(self) -> None:
        base = parse_if_match(
            "printer-4",
            EditPrecondition(if_match=_tag("printer-4"), contract="conditional-v1"),
        )

        assert base == EditingBase(edit_epoch=EPOCH, edit_version=3)

    def test_accepts_a_tag_without_a_declared_contract(self) -> None:
        base = parse_if_match(
            "vault-config", EditPrecondition(if_match=_tag("vault-config"))
        )

        assert base == EditingBase(edit_epoch=EPOCH, edit_version=3)

    def test_treats_a_request_without_preconditions_as_unconditional(self) -> None:
        assert parse_if_match("vault-config", EditPrecondition()) is None

    def test_requires_a_tag_once_the_conditional_contract_is_declared(self) -> None:
        error = _fails("vault-config", EditPrecondition(contract="conditional-v1"))

        assert (error.code, error.kind) == (
            "edit_precondition_required",
            ErrorKind.PRECONDITION_REQUIRED,
        )

    def test_rejects_an_unknown_contract(self) -> None:
        error = _fails(
            "vault-config",
            EditPrecondition(if_match=_tag("vault-config"), contract="conditional-v2"),
        )

        assert error.code == "edit_contract_invalid"

    @pytest.mark.parametrize(
        "if_match",
        [
            pytest.param(_tag("printer-40"), id="another-aggregate-sharing-a-prefix"),
            pytest.param(_tag("printer-4", epoch="0" * 31), id="short-epoch"),
            pytest.param(_tag("printer-4", epoch="G" * 32), id="non-hex-epoch"),
            pytest.param(_tag("printer-4", version=0), id="version-zero"),
            pytest.param(_tag("printer-4", version="07"), id="leading-zero-version"),
            pytest.param(_tag("printer-4")[1:-1], id="unquoted"),
        ],
    )
    def test_reports_a_conflict_for_a_tag_of_another_aggregate_or_shape(
        self, if_match: str
    ) -> None:
        error = _fails("printer-4", EditPrecondition(if_match=if_match))

        assert (error.code, error.kind) == (
            "edit_conflict",
            ErrorKind.PRECONDITION_FAILED,
        )

    def test_matches_the_aggregate_literally(self) -> None:
        error = _fails("spool.man", EditPrecondition(if_match=_tag("spoolXman")))

        assert error.code == "edit_conflict"

    def test_accepts_the_largest_stored_version(self) -> None:
        base = parse_if_match(
            "search-settings",
            EditPrecondition(if_match=_tag("search-settings", version=MAX_VERSION)),
        )

        assert base is not None
        assert base.edit_version == MAX_VERSION

    @pytest.mark.parametrize(
        "version",
        [
            pytest.param(MAX_VERSION + 1, id="one-past-int64"),
            pytest.param(10**19, id="one-digit-longer"),
        ],
    )
    def test_reports_a_conflict_for_a_version_beyond_int64(self, version: int) -> None:
        error = _fails(
            "search-settings",
            EditPrecondition(if_match=_tag("search-settings", version=version)),
        )

        assert (error.code, error.kind) == (
            "edit_conflict",
            ErrorKind.PRECONDITION_FAILED,
        )
