"""Tests for the Spoolman client and consumption write-back helper."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from sqlmodel import Session

from app.db.models import PrintJob, PrintJobState
from app.modules.administration import runtime_config
from app.modules.printing.spoolman import (
    SpoolmanClient,
    SpoolmanError,
    SpoolmanFailure,
    get_spoolman_client,
)
from tests.factories import print_job_config


def _mock_resp(status_code: int, json_value=None, text: str = ""):
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = json_value if json_value is not None else {}
    resp.text = text
    return resp


class TestSpoolmanClient:
    def test_a_malformed_base_url_is_a_spoolman_error(self):
        client = SpoolmanClient("http://spoolman.local:79l2")

        with pytest.raises(SpoolmanError):
            asyncio.run(client.health_check())

    def test_list_spools_rejects_truncated_inventory(self):
        client = SpoolmanClient("http://spoolman.local:7912")
        response = _mock_resp(200, [{"id": 1}])
        response.headers = {"x-total-count": "2"}
        with patch("app.modules.printing.spoolman.get_http_client") as http:
            http.return_value.request = AsyncMock(return_value=response)
            with pytest.raises(SpoolmanError) as error:
                asyncio.run(client.list_spools(include_archived=True))
        assert error.value.public_detail()["reason"] == "malformed_inventory"

    def test_list_spools_accepts_an_empty_array(self):
        client = SpoolmanClient("http://spoolman.local:7912")
        with patch("app.modules.printing.spoolman.get_http_client") as mock_get_client:
            mock_get_client.return_value.request = AsyncMock(
                return_value=_mock_resp(200, [])
            )
            assert asyncio.run(client.list_spools()) == []

    def test_list_spools_returns_provider_facts(self):
        client = SpoolmanClient("http://spoolman.local:7912")
        rows = [
            {"id": 1, "archived": False, "filament": {"id": 1}, "used_weight": 0.0},
            {
                "id": 2**31 - 1,
                "archived": False,
                "filament": {
                    "id": 2**31 - 1,
                    "name": "Azul profundo",
                    "color_hex": "294FAA",
                    "vendor": {"name": "Estuario", "extra": {}},
                    "registered": "2026-12-12T11:40:30Z",
                },
                "remaining_weight": 0.14999999999997726,
                "location": "Cajón 3 🧵",
                "tags": [],
            },
            {"id": 3, "remaining_weight": -0.02, "filament": None, "location": None},
        ]
        with patch("app.modules.printing.spoolman.get_http_client") as mock_get_client:
            mock_get_client.return_value.request = AsyncMock(
                return_value=_mock_resp(200, rows)
            )
            assert asyncio.run(client.list_spools()) == rows

    @pytest.mark.parametrize(
        ("include_archived", "expected_ids"),
        [(False, [1]), (True, [1, 2])],
        ids=["active", "include-archived"],
    )
    def test_list_spools_respects_the_archived_filter(
        self, include_archived, expected_ids
    ):
        client = SpoolmanClient("http://spoolman.local:7912")
        resp = _mock_resp(
            200, [{"id": 1, "archived": False}, {"id": 2, "archived": True}]
        )
        with patch("app.modules.printing.spoolman.get_http_client") as mock_get_client:
            mock_get_client.return_value.request = AsyncMock(return_value=resp)
            result = asyncio.run(client.list_spools(include_archived=include_archived))
            assert [s["id"] for s in result] == expected_ids
            call = mock_get_client.return_value.request.call_args
            assert call.kwargs["params"] == {
                "allow_archived": "true" if include_archived else "false"
            }

    @pytest.mark.parametrize(
        "payload",
        [
            pytest.param({"spools": []}, id="wrong-envelope"),
            pytest.param([{"id": 1}, "broken"], id="non-object-row"),
            pytest.param([{"id": 1}, {}], id="missing-id"),
            pytest.param([{"id": 1}, {"id": None}], id="null-id"),
            pytest.param([{"id": 1}, {"id": True}], id="boolean-id"),
            pytest.param([{"id": 1}, {"id": "2"}], id="numeric-string-id"),
            pytest.param([{"id": 1}, {"id": 2.0}], id="float-id"),
            pytest.param([{"id": 1}, {"id": 0}], id="zero-id"),
            pytest.param([{"id": 1}, {"id": -1}], id="negative-id"),
            pytest.param([{"id": 1}, {"id": 2**53}], id="unsafe-js-id"),
            pytest.param([{"id": 1}, {"id": 2**31}], id="oversized-spool-id"),
            pytest.param(
                [{"id": 7, "filament": {"id": 2**31}}], id="oversized-filament-id"
            ),
            pytest.param([{"id": 1}, {"id": 1}], id="duplicate-id"),
            pytest.param(
                [{"id": 1}, {"id": 2, "archived": "false"}], id="invalid-archive"
            ),
            pytest.param([{"id": 1}, {"id": 2, "filament": []}], id="invalid-filament"),
            pytest.param(
                [{"id": 1}, {"id": 2, "filament": {"id": "4"}}],
                id="invalid-filament-id",
            ),
            pytest.param(
                [{"id": 1}, {"id": 2, "filament": {"vendor": True}}],
                id="invalid-vendor",
            ),
            pytest.param(
                [{"id": 1}, {"id": 2, "location": ["shelf"]}], id="invalid-text"
            ),
            pytest.param(
                [{"id": 1}, {"id": 2, "location": "\ud800"}], id="invalid-unicode"
            ),
            pytest.param(
                [{"id": 1}, {"id": 2, "remaining_weight": "0"}], id="string-weight"
            ),
            pytest.param(
                [{"id": 1}, {"id": 2, "used_weight": True}], id="boolean-weight"
            ),
            pytest.param(
                [{"id": 1}, {"id": 2, "remaining_weight": float("inf")}],
                id="nonfinite-weight",
            ),
            pytest.param(
                [{"id": 1}, {"id": 2, "price": 2**1024}], id="out-of-range-price"
            ),
            pytest.param(
                [{"id": 1}, {"id": 2, "filament": {"weight": float("nan")}}],
                id="nonfinite-filament-weight",
            ),
        ],
    )
    def test_list_spools_rejects_an_invalid_snapshot(self, payload):
        client = SpoolmanClient("http://spoolman.local:7912")
        with patch("app.modules.printing.spoolman.get_http_client") as mock_get_client:
            mock_get_client.return_value.request = AsyncMock(
                return_value=_mock_resp(200, payload)
            )
            with pytest.raises(SpoolmanError) as exc:
                asyncio.run(client.list_spools())
        assert exc.value.public_detail() == {
            "code": "spoolman_unavailable",
            "reason": "malformed_inventory",
            "http_status": None,
        }

    def test_use_spool_weight_puts_use_weight(self):
        client = SpoolmanClient("http://spoolman.local:7912")
        resp = _mock_resp(200, {"id": 5, "remaining_weight": 900})
        with patch("app.modules.printing.spoolman.get_http_client") as mock_get_client:
            mock_get_client.return_value.request = AsyncMock(return_value=resp)
            asyncio.run(client.use_spool_weight(5, 12.5))
            call = mock_get_client.return_value.request.call_args
            assert call.args[0] == "PUT"
            assert call.args[1].endswith("/api/v1/spool/5/use")
            assert call.kwargs["json"] == {"use_weight": 12.5}

    def test_http_error_becomes_spoolman_error(self):
        client = SpoolmanClient("http://spoolman.local:7912")
        resp = _mock_resp(500, text="boom")
        with patch("app.modules.printing.spoolman.get_http_client") as mock_get_client:
            mock_get_client.return_value.request = AsyncMock(return_value=resp)
            with pytest.raises(SpoolmanError, match="spoolman 500") as exc:
                asyncio.run(client.health_check())
            assert (exc.value.code, exc.value.http_status) == (
                SpoolmanFailure.HTTP,
                500,
            )
            assert exc.value.public_detail() == {
                "code": "spoolman_unavailable",
                "reason": "http",
                "http_status": 500,
            }

    def test_api_key_sets_auth_headers(self):
        client = SpoolmanClient("http://spoolman.local:7912", api_key="secret")
        headers = client._headers()
        assert headers["Authorization"] == "Bearer secret"
        assert headers["X-Api-Key"] == "secret"

    @pytest.mark.parametrize(
        ("failure", "code"),
        [
            (httpx.ConnectError("connection refused"), SpoolmanFailure.UNREACHABLE),
            (httpx.ConnectTimeout("connect timed out"), SpoolmanFailure.TIMEOUT),
            (httpx.ReadTimeout("read timed out"), SpoolmanFailure.TIMEOUT),
            (httpx.RemoteProtocolError("peer closed"), SpoolmanFailure.TRANSPORT),
        ],
        ids=["refused", "connect-timeout", "read-timeout", "protocol"],
    )
    def test_transport_error_is_classified_by_its_type(self, failure, code):
        client = SpoolmanClient("http://spoolman.local:7912")
        with patch("app.modules.printing.spoolman.get_http_client") as mock_get_client:
            mock_get_client.return_value.request = AsyncMock(side_effect=failure)
            with pytest.raises(SpoolmanError, match="transport error") as exc:
                asyncio.run(client.health_check())
            assert (exc.value.code, exc.value.http_status) == (code, None)

    def test_transport_error_falls_back_to_exception_class_name(self):
        # httpx connect errors sometimes stringify to "" — the client should
        # fall back to the exception class name so the UI shows something.
        client = SpoolmanClient("http://spoolman.local:7912")
        with patch("app.modules.printing.spoolman.get_http_client") as mock_get_client:
            mock_get_client.return_value.request = AsyncMock(
                side_effect=httpx.ConnectError("")
            )
            with pytest.raises(SpoolmanError, match="ConnectError"):
                asyncio.run(client.health_check())

    def test_non_json_response_wraps_raw_text(self):
        client = SpoolmanClient("http://spoolman.local:7912")
        resp = MagicMock()
        resp.status_code = 200
        resp.json.side_effect = ValueError("not json")
        resp.text = "plain text body"
        with patch("app.modules.printing.spoolman.get_http_client") as mock_get_client:
            mock_get_client.return_value.request = AsyncMock(return_value=resp)
            result = asyncio.run(client.health_check())
            assert result == {"raw": "plain text body"}

    def test_health_check_wraps_non_dict_response(self):
        client = SpoolmanClient("http://spoolman.local:7912")
        resp = _mock_resp(200, ["unexpected", "list"])
        with patch("app.modules.printing.spoolman.get_http_client") as mock_get_client:
            mock_get_client.return_value.request = AsyncMock(return_value=resp)
            result = asyncio.run(client.health_check())
            assert result == {"raw": ["unexpected", "list"]}

    def test_list_vendors_unwraps_list(self):
        client = SpoolmanClient("http://spoolman.local:7912")
        resp = _mock_resp(200, [{"id": 1, "name": "Prusament"}])
        with patch("app.modules.printing.spoolman.get_http_client") as mock_get_client:
            mock_get_client.return_value.request = AsyncMock(return_value=resp)
            result = asyncio.run(client.list_vendors())
            assert result == [{"id": 1, "name": "Prusament"}]

    def test_list_vendors_defensive_default_on_non_list(self):
        client = SpoolmanClient("http://spoolman.local:7912")
        resp = _mock_resp(200, {"unexpected": "dict"})
        with patch("app.modules.printing.spoolman.get_http_client") as mock_get_client:
            mock_get_client.return_value.request = AsyncMock(return_value=resp)
            assert asyncio.run(client.list_vendors()) == []

    def test_list_filaments_unwraps_list(self):
        client = SpoolmanClient("http://spoolman.local:7912")
        resp = _mock_resp(200, [{"id": 5, "material": "PLA"}])
        with patch("app.modules.printing.spoolman.get_http_client") as mock_get_client:
            mock_get_client.return_value.request = AsyncMock(return_value=resp)
            result = asyncio.run(client.list_filaments())
            assert result == [{"id": 5, "material": "PLA"}]

    def test_get_spool_unwraps_dict(self):
        client = SpoolmanClient("http://spoolman.local:7912")
        resp = _mock_resp(200, {"id": 9, "remaining_weight": 500})
        with patch("app.modules.printing.spoolman.get_http_client") as mock_get_client:
            mock_get_client.return_value.request = AsyncMock(return_value=resp)
            result = asyncio.run(client.get_spool(9))
            assert result == {"id": 9, "remaining_weight": 500}

    def test_get_spool_defensive_default_on_non_dict(self):
        client = SpoolmanClient("http://spoolman.local:7912")
        resp = _mock_resp(200, ["not", "a", "dict"])
        with patch("app.modules.printing.spoolman.get_http_client") as mock_get_client:
            mock_get_client.return_value.request = AsyncMock(return_value=resp)
            result = asyncio.run(client.get_spool(9))
            assert result == {"raw": ["not", "a", "dict"]}


class TestGetSpoolmanClient:
    def test_raises_not_configured_without_base_url(self, db_session: Session):
        with pytest.raises(SpoolmanError) as exc:
            get_spoolman_client(db_session)
        assert exc.value.code == "not_configured"

    def test_builds_from_config(self, db_session: Session):
        runtime_config.set_spoolman_config(
            db_session, base_url="http://spoolman.local:7912", api_key="k"
        )
        client = get_spoolman_client(db_session)
        assert client.base_url == "http://spoolman.local:7912"
        assert client.api_key == "k"


def _completed_job(spool_id=None, grams=None) -> PrintJob:
    return print_job_config(
        id=42,
        printer_id=1,
        file_id=1,
        model_id=1,
        remote_filename="part.gcode",
        state=PrintJobState.COMPLETED,
        spool_id=spool_id,
        filament_used_g=grams,
    )
