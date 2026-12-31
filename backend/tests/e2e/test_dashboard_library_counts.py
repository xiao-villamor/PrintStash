"""A dashboard reads library totals with a read-only key (#626).

Homarr and similar dashboards poll one URL with a stored credential. A member
creates a **Read library** key, and the dashboard sends it straight to
``/models/stats/library``: no login exchange, counts limited to the member's
collections, and no route to the vault-wide summary.
"""

import pytest

from tests.factories import (
    a_member_who_can_see_one_collection,
    bearer,
    build_file,
    build_model,
)


class TestDashboardLibraryCounts:
    @pytest.mark.asyncio
    async def test_reads_member_totals_with_a_read_library_key(
        self, api, e2e_db, superuser_headers
    ):
        member, allowed, denied = a_member_who_can_see_one_collection(e2e_db)
        build_file(e2e_db, allowed, filename="bracket.stl")
        build_file(e2e_db, allowed, filename="bracket.3mf")
        build_file(e2e_db, denied, filename="hidden.stl")
        build_model(
            e2e_db, "Trashed", collection_id=allowed.collection_id, trashed=True
        )
        issued = await api.post(
            "/api/v1/auth/api-keys",
            headers=bearer(member),
            json={"name": "Homarr", "access": "library_read"},
        )
        assert issued.status_code == 200, issued.text
        dashboard = {"Authorization": f"Bearer {issued.json()['api_key']}"}

        counts = await api.get("/api/v1/models/stats/library", headers=dashboard)

        assert counts.status_code == 200, counts.text
        assert counts.json() == {"model_count": 1, "file_count": 2}
        vault_summary = await api.get("/api/v1/models/stats", headers=dashboard)
        assert vault_summary.status_code == 403
