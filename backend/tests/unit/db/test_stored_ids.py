"""The primary key of a stored row, for callers that write it elsewhere.

A row holds no id until it is flushed. Reading the missing id as a value would
link other rows to nothing, so it raises before anything is written.
"""

from __future__ import annotations

import pytest

from app.db.models import SavedView
from app.db.stored_ids import stored_id


class TestStoredId:
    def test_returns_the_id_of_a_stored_row(self) -> None:
        assert stored_id(SavedView(id=7, user_id=1, name="Bench")) == 7

    def test_refuses_a_row_that_was_never_stored(self) -> None:
        with pytest.raises(RuntimeError, match="SavedView has no stored id"):
            stored_id(SavedView(user_id=1, name="Bench"))
