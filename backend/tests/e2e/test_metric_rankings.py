"""The metric API ranks a library-sized metric without sending the library."""

import pytest
from pydantic import SecretStr
from sqlalchemy import insert
from sqlmodel import col, select

from app.core.config import _overlay
from app.core.time import utcnow
from app.db.models import (
    DesignVersion,
    DesignVersionOrigin,
    File,
    JobKind,
    Model,
    PrintJob,
    PrintJobState,
)
from app.modules.identity.auth import create_access_token
from app.modules.work import nudge
from tests.factories.analytics import build_statistics_vault
from tests.factories.library import build_file, build_model
from tests.factories.library_scale import build_library_at_scale
from tests.factories.printers import build_print_job

_METRICS = "/api/v1/analytics/metrics"
_LIBRARY = 3_000


@pytest.fixture
def project(e2e_db, monkeypatch, tmp_path, work_engine):
    monkeypatch.setitem(_overlay, "data_root", tmp_path)
    monkeypatch.setitem(
        _overlay, "analytics_url", SecretStr("duckdb:///analytics/prints.duckdb")
    )

    def run():
        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()

    return run


def _print_whole_library(session) -> None:
    """One completed print for each of thousands of Models in their own collections."""
    build_library_at_scale(session, collections=_LIBRARY, models=_LIBRARY)
    ids = session.exec(select(Model.id).order_by(col(Model.id))).all()
    template = build_file(session, session.get_one(Model, ids[0]))
    job = build_print_job(
        session, template, state=PrintJobState.COMPLETED, finished_at=utcnow()
    )
    session.refresh(template)
    session.refresh(job)
    file_columns = template.model_dump(
        exclude={"id", "model_id", "design_version_id", "path", "sha256"}
    )
    job_columns = job.model_dump(exclude={"id", "model_id", "file_id"})
    session.exec(
        insert(DesignVersion),
        params=[
            {"model_id": id, "number": 1, "origin": DesignVersionOrigin.CREATED}
            for id in ids[1:]
        ],
    )
    versions = dict(
        session.exec(select(DesignVersion.model_id, DesignVersion.id)).all()
    )
    session.exec(
        insert(File),
        params=[
            {
                **file_columns,
                "model_id": id,
                "design_version_id": versions[id],
                "path": f"scale/{id}",
                "sha256": f"{id:064x}",
            }
            for id in ids[1:]
        ],
    )
    artifacts = session.exec(
        select(File.id, File.model_id).where(col(File.id) != template.id)
    ).all()
    session.exec(
        insert(PrintJob),
        params=[
            {**job_columns, "file_id": file_id, "model_id": model_id}
            for file_id, model_id in artifacts
        ],
    )
    session.commit()


class TestMetricRankings:
    @pytest.mark.asyncio
    async def test_answer_stays_small_for_thousands_of_printed_models(
        self, api, superuser_headers, e2e_db, project
    ):
        _print_whole_library(e2e_db)
        project()

        for metric, sort in (
            ("top_models", "completed"),
            ("top_models", "name"),
            ("printed_revisions", "revisions"),
            ("collection_totals", "print_hours"),
        ):
            result = await api.get(
                f"{_METRICS}/{metric}",
                params={"limit": 8, "sort_by": sort},
                headers=superuser_headers,
            )

            assert result.status_code == 200, result.text
            assert len(result.json()["rows"]) == 8
            assert len(result.content) < 5_000

    @pytest.mark.asyncio
    async def test_answer_stays_small_for_thousands_of_unprinted_models(
        self, api, superuser_headers, e2e_db, project
    ):
        build_library_at_scale(e2e_db, collections=10, models=_LIBRARY)
        project()

        result = await api.get(
            f"{_METRICS}/unprinted_models",
            params={"limit": 8},
            headers=superuser_headers,
        )

        assert result.status_code == 200, result.text
        body = result.json()
        assert body["ranking"] == {"groups": _LIBRARY, "total": None, "largest": None}
        assert len(body["rows"]) == len(body["labels"]["models"]) == 8
        assert len(result.content) < 5_000

    @pytest.mark.asyncio
    async def test_ranks_for_a_collection_viewer_in_the_order_they_ask(
        self, api, e2e_db, project
    ):
        vault = build_statistics_vault(e2e_db)
        vault.model.name = "Zebra"
        busier = build_model(e2e_db, collection=vault.visible, name="Anchor")
        private = build_model(e2e_db, collection=vault.restricted, name="Aardvark")
        for model, prints in ((busier, 2), (private, 5)):
            artifact = build_file(e2e_db, model)
            for _ in range(prints):
                build_print_job(e2e_db, artifact, state=PrintJobState.COMPLETED)
        e2e_db.commit()
        project()
        token = create_access_token(
            vault.viewer.id, vault.viewer.username, scope="read"
        )

        result = await api.get(
            f"{_METRICS}/top_models",
            params={"limit": 1, "sort_by": "completed", "direction": "asc"},
            headers={"Authorization": f"Bearer {token}"},
        )

        assert result.status_code == 200, result.text
        body = result.json()
        assert [row["keys"]["model_id"] for row in body["rows"]] == [vault.model.id]
        assert body["labels"]["models"] == {str(vault.model.id): "Zebra"}
        assert body["ranking"] == {"groups": 2, "total": 3, "largest": 2}

    @pytest.mark.asyncio
    async def test_caller_without_a_limit_still_reads_every_group(
        self, api, superuser_headers, e2e_db, project
    ):
        build_library_at_scale(e2e_db, collections=2, models=120)
        project()

        result = await api.get(
            f"{_METRICS}/unprinted_models", headers=superuser_headers
        )

        assert result.status_code == 200, result.text
        body = result.json()
        assert len(body["rows"]) == len(body["labels"]["models"]) == 120
        assert body["ranking"] is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("metric", "params"),
        [
            ("top_models", {"limit": 0}),
            ("top_models", {"limit": 101}),
            ("top_models", {"limit": 8, "sort_by": "colour"}),
            ("top_models", {"limit": 8, "direction": "sideways"}),
            ("top_models", {"sort_by": "name"}),
            ("top_models", {"direction": "asc"}),
            ("top_models", {"limit": 8, "sort_by": "total_cost"}),
            ("print_cost", {"limit": 8}),
        ],
        ids=[
            "zero",
            "above-maximum",
            "unknown-column",
            "unknown-direction",
            "column-without-limit",
            "direction-without-limit",
            "column-of-another-metric",
            "metric-without-groups",
        ],
    )
    async def test_refuses_a_cut_it_cannot_make(
        self, api, superuser_headers, project, metric, params
    ):
        project()

        result = await api.get(
            f"{_METRICS}/{metric}", params=params, headers=superuser_headers
        )

        assert result.status_code == 422, result.text
