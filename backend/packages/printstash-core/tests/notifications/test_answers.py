"""A receiver can answer 200 and still refuse the message."""

import json

import pytest

from printstash_core.notifications import NotificationTarget, Refusal, read_refusal

BARK = NotificationTarget.BARK
WECOM = NotificationTarget.WECOM
FEISHU = NotificationTarget.FEISHU
DINGTALK = NotificationTarget.DINGTALK


class TestReadRefusal:
    @pytest.mark.parametrize(
        ("target", "answer"),
        [
            (BARK, {"code": 200, "message": "success", "timestamp": 1}),
            (WECOM, {"errcode": 0, "errmsg": "ok"}),
            (FEISHU, {"code": 0, "msg": "success", "data": {}}),
            (DINGTALK, {"errcode": 0, "errmsg": "ok"}),
        ],
    )
    def test_an_accepted_message_is_no_refusal(self, target, answer):
        assert read_refusal(target, json.dumps(answer).encode()) is None

    @pytest.mark.parametrize(
        ("target", "answer", "code"),
        [
            (BARK, {"code": 400, "message": "device key is empty"}, 400),
            (WECOM, {"errcode": 93000, "errmsg": "invalid webhook url"}, 93000),
            (FEISHU, {"code": 19021, "msg": "sign match fail"}, 19021),
            (DINGTALK, {"errcode": 310000, "errmsg": "sign not match"}, 310000),
        ],
    )
    def test_a_refusal_keeps_only_its_number(self, target, answer, code):
        assert read_refusal(target, json.dumps(answer).encode()) == Refusal(code)

    @pytest.mark.parametrize(
        ("target", "answer", "seconds"),
        [
            (WECOM, {"errcode": 45009}, 60),
            (FEISHU, {"code": 11232}, 60),
            (DINGTALK, {"errcode": 410100}, 600),
        ],
    )
    def test_a_rate_limit_says_when_to_try_again(self, target, answer, seconds):
        refusal = read_refusal(target, json.dumps(answer).encode())

        assert refusal is not None
        assert refusal.retry_after == seconds

    @pytest.mark.parametrize(
        "target",
        [
            NotificationTarget.WEBHOOK,
            NotificationTarget.DISCORD,
            NotificationTarget.TELEGRAM,
            NotificationTarget.NTFY,
        ],
    )
    def test_the_status_alone_decides_for_other_targets(self, target):
        assert read_refusal(target, b"anything") is None

    @pytest.mark.parametrize(
        "body",
        [b"", b"<html>login</html>", b"\xff", b"[]", b"{}", b'{"errcode": "0"}'],
        ids=["empty", "page", "bytes", "list", "no-code", "text-code"],
    )
    def test_an_answer_from_something_else_is_a_refusal(self, body):
        assert read_refusal(WECOM, body) == Refusal(None)
