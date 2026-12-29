"""A user exports a set of 32 STL files as one 3MF laid out on their bed (#1072)."""

from __future__ import annotations

import random

import pytest

from tests.e2e._jobs import completed_job
from tests.factories.meshes import box_stl, exported_items

PARTS = 32
BED_MM = 270
SPACING_MM = 4


def _sizes() -> list[tuple[float, float, float]]:
    rng = random.Random(1072)
    return [
        (rng.randint(15, 60), rng.randint(15, 45), rng.randint(2, 40))
        for _ in range(PARTS)
    ]


@pytest.mark.usefixtures("native_3mf")
class TestMultipartExport:
    @pytest.mark.asyncio
    async def test_a_set_of_32_stl_files_becomes_one_editable_3mf(
        self, api, superuser_headers
    ):
        headers = superuser_headers
        disabled = await api.put(
            "/api/v1/config", headers=headers, json={"derivatives_mesh_enabled": False}
        )
        assert disabled.status_code == 200, disabled.text
        sizes = {f"Part {index:02d}": size for index, size in enumerate(_sizes())}
        parts = []
        for name, size in sizes.items():
            job = await completed_job(
                api,
                await api.post(
                    "/api/v1/ingest/model",
                    headers=headers,
                    files={"file": (f"{name}.stl", box_stl(*size), "application/sla")},
                ),
                headers,
            )
            parts.append(
                {
                    "name": name,
                    "quantity": 1,
                    "choices": [{"model_id": job["model_id"]}],
                }
            )
        created = await api.post(
            "/api/v1/multipart-models",
            headers=headers,
            json={"name": "Rocket", "parts": parts},
        )
        assert created.status_code == 201, created.text
        url = f"/api/v1/multipart-models/{created.json()['id']}/export"

        options = (await api.get(url, headers=headers)).json()["parts"]
        layout = {
            "parts": [
                {
                    "part_id": part["id"],
                    "file_id": part["files"][0]["id"],
                    "quantity": part["quantity"],
                }
                for part in options
            ],
            "bed_width_mm": BED_MM,
            "bed_depth_mm": BED_MM,
            "spacing_mm": SPACING_MM,
        }
        job = await completed_job(
            api, await api.post(url, headers=headers, json=layout), headers
        )
        (file,) = job["result"]["exported"]
        download = await api.get(
            f"/api/v1/multipart-exports/{job['result']['export_id']}"
            f"/files/{file['number']}",
            headers=headers,
        )

        assert download.status_code == 200, download.text
        items = exported_items(download.content)
        assert {item.name: item.size for item in items} == sizes
        assert len(items) == PARTS
        for item in items:
            assert min(item.minimum) >= -1e-6
            assert max(item.maximum[:2]) <= BED_MM + 1e-6
