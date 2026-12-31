"""The Spoolman target trigger exists only for the dialects that define it."""

import pytest
from sqlalchemy import create_mock_engine

from app.db import spoolman_target_contract


def _mysql():
    return create_mock_engine("mysql://", lambda *_args, **_kwargs: None)


class TestDialectSupport:
    """Installation and removal name the dialects they support."""

    def test_install_refuses_an_unsupported_dialect(self):
        with pytest.raises(
            ValueError, match="spoolman_target_contract_dialect_unsupported"
        ):
            spoolman_target_contract.install(_mysql())

    def test_uninstall_refuses_an_unsupported_dialect(self):
        with pytest.raises(
            ValueError, match="spoolman_target_contract_dialect_unsupported"
        ):
            spoolman_target_contract.uninstall(_mysql())
