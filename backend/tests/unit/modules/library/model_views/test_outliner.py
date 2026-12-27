"""A collection can match a search but cannot be rendered as a leaf."""

from types import SimpleNamespace

import pytest

from app.modules.library.model_views.outliner import entry_response, match_response
from app.schemas.outliner import OutlinerCollectionMatch


class TestOutliner:
    def test_collection_is_only_a_search_match(self):
        row = SimpleNamespace(
            kind="collection",
            id=7,
            name="Lamps",
            collection_id=None,
            collection=None,
            edit_version=1,
            edit_epoch=1,
        )
        assert isinstance(match_response(row, {}), OutlinerCollectionMatch)
        with pytest.raises(ValueError, match="outliner_entry_is_a_collection"):
            entry_response(row, {})
