"""Pricing template persistence, unique names and route permissions."""

import pytest

TEMPLATES = "/api/v1/pricing-templates"


class TestPricingTemplates:
    def test_saves_named_pricing_rates(self, client, auth_headers):
        template = {"name": "Wholesale", "margin_percent": 20, "tax_percent": 10}
        created = client.post(TEMPLATES, headers=auth_headers, json=template)
        assert created.status_code == 201, created.text
        assert client.get(TEMPLATES, headers=auth_headers).json() == [created.json()]

    def test_rejects_duplicate_template_names(self, client, auth_headers):
        template = {"name": "Wholesale", "margin_percent": 20, "tax_percent": 10}
        client.post(TEMPLATES, headers=auth_headers, json=template)
        response = client.post(TEMPLATES, headers=auth_headers, json=template)
        assert response.status_code == 409

    def test_removes_a_pricing_template(self, client, auth_headers):
        template = {"name": "Wholesale", "margin_percent": 20, "tax_percent": 10}
        created = client.post(TEMPLATES, headers=auth_headers, json=template).json()
        assert (
            client.delete(
                f"{TEMPLATES}/{created['id']}", headers=auth_headers
            ).status_code
            == 204
        )
        assert client.get(TEMPLATES, headers=auth_headers).json() == []

    def test_restricts_template_writes_to_admins(self, client, user_headers):
        template = {"name": "Wholesale", "margin_percent": 20, "tax_percent": 10}
        assert (
            client.post(TEMPLATES, headers=user_headers(), json=template).status_code
            == 403
        )

    @pytest.mark.parametrize(
        "method,path",
        [
            ("GET", TEMPLATES),
            ("POST", TEMPLATES),
            ("PUT", f"{TEMPLATES}/unused"),
            ("DELETE", f"{TEMPLATES}/unused"),
        ],
    )
    def test_template_access_requires_a_session(self, client, method, path):
        assert client.request(method, path).status_code == 401

    def test_only_admins_can_remove_templates(self, client, auth_headers, user_headers):
        created = client.post(
            TEMPLATES,
            headers=auth_headers,
            json={"name": "Wholesale", "margin_percent": 20, "tax_percent": 10},
        ).json()
        assert (
            client.delete(
                f"{TEMPLATES}/{created['id']}", headers=user_headers()
            ).status_code
            == 403
        )
        assert client.get(TEMPLATES, headers=auth_headers).json() == [created]


WHOLESALE = {"name": "Wholesale", "margin_percent": 20.5, "tax_percent": 10}
RETAIL = {"name": "Retail", "margin_percent": 55, "tax_percent": 21}


class TestUpdateTemplate:
    @pytest.fixture
    def saved(self, client, auth_headers):
        return client.post(TEMPLATES, headers=auth_headers, json=WHOLESALE).json()

    def _put(self, client, headers, template_id, values, expected):
        return client.put(
            f"{TEMPLATES}/{template_id}",
            headers=headers,
            json={**values, "expected": expected},
        )

    def test_replaces_the_saved_values(self, client, auth_headers, saved):
        response = self._put(client, auth_headers, saved["id"], RETAIL, WHOLESALE)

        assert response.status_code == 200, response.text
        assert client.get(TEMPLATES, headers=auth_headers).json() == [
            {"id": saved["id"], **RETAIL}
        ]

    def test_keeps_a_change_made_since_the_template_was_read(
        self, client, auth_headers, saved
    ):
        other = {**WHOLESALE, "margin_percent": 30}
        self._put(client, auth_headers, saved["id"], other, WHOLESALE)

        response = self._put(client, auth_headers, saved["id"], RETAIL, WHOLESALE)

        assert response.status_code == 409
        assert response.json()["detail"] == "pricing_template_changed"
        assert client.get(TEMPLATES, headers=auth_headers).json() == [
            {"id": saved["id"], **other}
        ]

    def test_refuses_the_name_of_another_template(self, client, auth_headers, saved):
        client.post(TEMPLATES, headers=auth_headers, json=RETAIL)

        response = self._put(client, auth_headers, saved["id"], RETAIL, WHOLESALE)

        assert response.status_code == 409
        assert response.json()["detail"] == "pricing_template_name_exists"

    def test_reports_a_deleted_template(self, client, auth_headers, saved):
        client.delete(f"{TEMPLATES}/{saved['id']}", headers=auth_headers)

        response = self._put(client, auth_headers, saved["id"], RETAIL, WHOLESALE)

        assert response.status_code == 404

    def test_rejects_rates_outside_their_range(self, client, auth_headers, saved):
        values = {**RETAIL, "margin_percent": 100}

        response = self._put(client, auth_headers, saved["id"], values, WHOLESALE)

        assert response.status_code == 422

    def test_only_admins_can_change_templates(
        self, client, auth_headers, user_headers, saved
    ):
        response = self._put(client, user_headers(), saved["id"], RETAIL, WHOLESALE)

        assert response.status_code == 403
        assert client.get(TEMPLATES, headers=auth_headers).json() == [saved]
