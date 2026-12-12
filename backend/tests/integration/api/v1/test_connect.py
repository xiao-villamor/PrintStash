"""A gateway never creates unauthenticated access to private labs."""

import pytest

from app.core.config import _overlay


class TestSiteAccess:
    def test_is_disabled_on_default_installation(
        self, client, auth_headers, monkeypatch
    ):
        monkeypatch.setitem(_overlay, "connect_dir", "")
        result = client.get("/api/v1/connect/sites", headers=auth_headers)
        assert result.status_code == 200
        assert result.json() == {"enabled": False, "sites": []}

    @pytest.mark.parametrize(
        "suffix", ["", "/farm/invite", "/farm/approve", "/farm/revoke", "/farm/bind"]
    )
    def test_rejects_anonymous_caller(self, client, suffix):
        method = client.post if suffix else client.get
        result = method("/api/v1/connect/sites" + suffix)
        assert result.status_code == 401

    @pytest.mark.parametrize(
        "suffix", ["", "/farm/invite", "/farm/approve", "/farm/revoke", "/farm/bind"]
    )
    def test_denies_non_admin(self, client, user_headers, suffix):
        method = client.post if suffix else client.get
        result = method("/api/v1/connect/sites" + suffix, headers=user_headers())
        assert result.status_code == 403

    @pytest.mark.parametrize(
        ("path", "payload"),
        [
            ("connect/sites/farm/invite", {}),
            ("printers/17/send", {"file_id": 1}),
            ("printers/17/start", {"remote_filename": "file.gcode"}),
            ("fleet/queue/17/resolve-dispatch", {"resolution": "did_not_print"}),
        ],
    )
    def test_requires_write_scope_even_for_admin(
        self, client, user_headers, path, payload
    ):
        result = client.post(
            "/api/v1/" + path,
            headers=user_headers(is_superuser=True, scope="read"),
            json=payload,
        )
        assert (
            result.status_code == 401
            and result.json()["detail"] == "insufficient_scope"
        )
