"""What an answer of the API means for the person who pressed a button."""

import httpx
import pytest
from printstash_core.printers.bambu_controls import ControlRefusal

from app.db.models import TelegramAction, TelegramOutcome
from app.modules.telegram.requests import Result, read
from app.modules.telegram.updates import command

PAUSE = TelegramAction.PAUSE
REPRINT = TelegramAction.REPRINT


def _answer(status: int, detail: object = None) -> httpx.Response:
    return httpx.Response(status, json={"detail": detail})


class TestRead:
    @pytest.mark.parametrize("status", [200, 201, 204])
    def test_success_is_done(self, status: int) -> None:
        assert read(PAUSE, httpx.Response(status)) == Result(TelegramOutcome.DONE)

    @pytest.mark.parametrize(
        ("action", "status", "detail", "refusal"),
        [
            (PAUSE, 401, "not_authenticated", "permission"),
            (PAUSE, 403, "printer_permission_denied", "permission"),
            (PAUSE, 409, "active_print_changed", "over"),
            (PAUSE, 404, "printer_not_found", "over"),
            (PAUSE, 409, "operation_not_supported_for_provider", "other"),
            (PAUSE, 409, next(iter(ControlRefusal)).value, "other"),
            (PAUSE, 503, "restore_in_progress", "busy"),
            (PAUSE, 429, "rate_limited", "busy"),
            (REPRINT, 409, {"code": "material_mismatch"}, "needs_web"),
            (REPRINT, 422, [{"loc": ["body"]}], "needs_web"),
        ],
    )
    def test_a_refusal_did_nothing(
        self, action: TelegramAction, status: int, detail: object, refusal: str
    ) -> None:
        assert read(action, _answer(status, detail)) == Result(
            TelegramOutcome.REFUSED, refusal
        )

    @pytest.mark.parametrize("status", [500, 502, 504])
    def test_a_failure_leaves_the_outcome_unknown(self, status: int) -> None:
        assert read(PAUSE, _answer(status, "provider_error")) == Result(None)

    def test_an_answer_without_json_is_read_by_its_status(self) -> None:
        assert read(PAUSE, httpx.Response(502, text="bad gateway")) == Result(None)


class TestCommand:
    @pytest.mark.parametrize(
        ("text", "name", "argument"),
        [
            ("/status", "status", None),
            ("/STATUS@Our_Bot", "status", None),
            ("/start  abc ", "start", "abc"),
            ("/start@our_bot abc", "start", "abc"),
        ],
    )
    def test_is_read(self, text: str, name: str, argument: str | None) -> None:
        found = command(text, "our_bot")
        assert found is not None and (found.name, found.argument) == (name, argument)

    @pytest.mark.parametrize("text", [None, "", "hello", "/status@another_bot"])
    def test_is_not_for_us(self, text: str | None) -> None:
        assert command(text, "our_bot") is None
