"""Library API keys restrict access, expire on schedule and stop on revocation."""

from datetime import datetime, timedelta, timezone

import pytest

from app.core.time import utcnow


@pytest.fixture
def issue_key(client, auth_headers):
    def issue(access: str, **fields):
        response = client.post(
            "/api/v1/auth/api-keys",
            headers=auth_headers,
            json={"name": "Assistant", "access": access, **fields},
        )
        assert response.status_code == 200, response.text
        return response.json()

    return issue


class TestLibraryKeys:
    def test_reads_models_with_a_library_key(self, client, issue_key):
        key = issue_key("library_read")

        response = client.get(
            "/api/v1/models/page", headers={"Authorization": f"Bearer {key['api_key']}"}
        )

        assert response.status_code == 200

    def test_read_permission_cannot_edit_model(self, client, issue_key, make_model):
        model = make_model("Original")
        key = issue_key("library_read")

        response = client.patch(
            f"/api/v1/models/{model.id}",
            headers={"Authorization": f"Bearer {key['api_key']}"},
            json={"name": "Changed"},
        )

        assert response.status_code == 403

    def test_library_key_cannot_create_credentials(self, client, issue_key):
        key = issue_key("library_write")

        response = client.post(
            "/api/v1/auth/api-keys",
            headers={"Authorization": f"Bearer {key['api_key']}"},
            json={"name": "Unrestricted"},
        )

        assert response.status_code == 403

    def test_revocation_disables_library_key(self, client, auth_headers, issue_key):
        key = issue_key("library_write")
        assert (
            client.delete(
                f"/api/v1/auth/api-keys/{key['id']}", headers=auth_headers
            ).status_code
            == 204
        )

        response = client.get(
            "/api/v1/models/page", headers={"Authorization": f"Bearer {key['api_key']}"}
        )

        assert response.status_code == 401

    def test_expiry_disables_library_key(self, client, issue_key, monkeypatch):
        expiry = datetime.now(timezone.utc) + timedelta(days=1)
        key = issue_key("library_read", expires_at=expiry.isoformat())
        monkeypatch.setattr(
            "app.modules.identity.auth.utcnow", lambda: utcnow() + timedelta(days=2)
        )

        response = client.get(
            "/api/v1/models/page", headers={"Authorization": f"Bearer {key['api_key']}"}
        )

        assert response.status_code == 401

    def test_records_successful_library_key_use(self, client, auth_headers, issue_key):
        key = issue_key("library_read")
        assert (
            client.get(
                "/api/v1/models/page",
                headers={"Authorization": f"Bearer {key['api_key']}"},
            ).status_code
            == 200
        )

        listed = client.get("/api/v1/auth/api-keys", headers=auth_headers).json()

        assert (
            next(row for row in listed if row["id"] == key["id"])["last_used_at"]
            is not None
        )

    def test_scoped_key_cannot_sign_in_for_an_account_token(
        self, client, issue_key, auth_headers
    ):
        key = issue_key("library_write")
        username = client.get("/api/v1/auth/me", headers=auth_headers).json()[
            "username"
        ]

        response = client.post(
            "/api/v1/auth/login",
            json={"username": username, "api_key": key["api_key"]},
        )

        assert response.status_code == 401

    def test_expiring_account_key_cannot_create_a_refresh_session(
        self, client, issue_key, auth_headers
    ):
        from app.modules.identity.auth import verify_access_token

        expiry = datetime.now(timezone.utc) + timedelta(minutes=5)
        key = issue_key("account", expires_at=expiry.isoformat())
        username = client.get("/api/v1/auth/me", headers=auth_headers).json()[
            "username"
        ]

        signed_in = client.post(
            "/api/v1/auth/login",
            json={"username": username, "api_key": key["api_key"], "remember_me": True},
        ).json()

        assert signed_in["refresh_token"] is None
        payload = verify_access_token(signed_in["access_token"])
        assert payload is not None
        assert payload["exp"] <= int(expiry.timestamp())

    @pytest.mark.parametrize(
        "endpoint", ["models/batch/move", "models/batch/tags", "multipart-models"]
    )
    def test_read_key_cannot_apply_advanced_library_writes(
        self, client, issue_key, endpoint
    ):
        key = issue_key("library_read")

        response = client.post(
            f"/api/v1/{endpoint}",
            headers={"Authorization": f"Bearer {key['api_key']}"},
            json={},
        )

        assert response.status_code == 403
