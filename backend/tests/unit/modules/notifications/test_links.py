"""A message only links to the address an administrator configured.

A wrong address would send people, and the token in some links, to another host.
"""

import pytest

from app.core.config import _overlay
from app.modules.notifications.links import maintenance_link, public_link


class TestPublicLink:
    def test_joins_the_path_to_the_configured_address(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setitem(_overlay, "public_url", " https://prints.example/shop/ ")

        assert public_link("/bed/1") == "https://prints.example/shop/bed/1"

    @pytest.mark.parametrize(
        "address",
        [
            pytest.param("", id="unset"),
            pytest.param("prints.example", id="no-scheme"),
            pytest.param("ftp://prints.example", id="other-scheme"),
            pytest.param("https://user:secret@prints.example", id="credentials"),
            pytest.param("https://prints.example/?next=1", id="query"),
            pytest.param("https://[prints", id="malformed"),
        ],
    )
    def test_gives_no_link_without_a_safe_address(
        self, monkeypatch: pytest.MonkeyPatch, address: str
    ) -> None:
        monkeypatch.setitem(_overlay, "public_url", address)

        assert public_link("/bed/1") is None
        assert maintenance_link() == "/settings?section=maintenance"
