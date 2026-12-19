"""Design Version ancestry stays an append-only DAG inside one Model.

A wrong parent would tell someone a design came from a version it did not,
and a cycle would make the history unreadable. These rules run before any
version row is written.
"""

import pytest

from printstash_core.library import (
    MAX_PARENTS,
    DesignHistoryError,
    validate_parents,
)


class TestValidateParents:
    def test_first_version_has_no_parents(self):
        assert validate_parents({}, []) == ()

    def test_keeps_the_requested_parent_order(self):
        assert validate_parents({10: 1, 11: 2, 12: 3}, [12, 11]) == (12, 11)

    def test_refuses_a_parent_for_the_first_version(self):
        with pytest.raises(DesignHistoryError) as error:
            validate_parents({}, [5])

        assert error.value.code == "design_version_parent_not_found"

    def test_requires_a_parent_after_the_first_version(self):
        with pytest.raises(DesignHistoryError) as error:
            validate_parents({10: 1}, [])

        assert error.value.code == "design_version_parents_required"

    def test_refuses_a_duplicate_parent(self):
        with pytest.raises(DesignHistoryError) as error:
            validate_parents({10: 1}, [10, 10])

        assert error.value.code == "design_version_parent_duplicate"

    def test_refuses_a_parent_outside_the_model(self):
        with pytest.raises(DesignHistoryError) as error:
            validate_parents({10: 1}, [99])

        assert error.value.code == "design_version_parent_not_found"

    def test_refuses_more_parents_than_the_limit(self):
        existing = {index: index for index in range(1, MAX_PARENTS + 2)}

        with pytest.raises(DesignHistoryError) as error:
            validate_parents(existing, list(existing))

        assert error.value.code == "design_version_parents_limit"
