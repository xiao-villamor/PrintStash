"""A designer bundle of per-part archives imports without unpacking it by hand."""

import pytest

from tests.e2e._jobs import completed_job
from tests.factories.content import binary_stl, rar_bytes, seven_zip_bytes, zip_bytes


class TestNestedArchiveImport:
    @pytest.mark.asyncio
    async def test_imports_models_from_archives_inside_an_uploaded_bundle(
        self, api, superuser_headers
    ) -> None:
        arm, hand = binary_stl(triangles=5), binary_stl(triangles=6)
        bundle = zip_bytes(
            {
                "parts/arm.rar": rar_bytes(
                    {"arm.stl": arm, "hand.7z": seven_zip_bytes({"hand.stl": hand})}
                )
            }
        )

        review = await completed_job(
            api,
            await api.post(
                "/api/v1/ingest/archive/inspect",
                headers=superuser_headers,
                files={"file": ("bundle.zip", bundle, "application/zip")},
            ),
            superuser_headers,
        )
        names = [e["name"] for e in review["result"]["entries"] if e["file_type"]]
        imported = await completed_job(
            api,
            await api.post(
                f"/api/v1/ingest/archive/{review['job_id']}/select",
                headers=superuser_headers,
                json={"names": names},
            ),
            superuser_headers,
        )

        assert sorted(names) == [
            "parts/arm.rar/arm.stl",
            "parts/arm.rar/hand.7z/hand.stl",
        ]
        assert imported["result"]["imported"] == 2
        models = await api.get("/api/v1/models", headers=superuser_headers)
        assert models.status_code == 200, models.text
        assert sorted(model["collection"] for model in models.json()) == [
            "bundle/parts/arm",
            "bundle/parts/arm/hand",
        ]
