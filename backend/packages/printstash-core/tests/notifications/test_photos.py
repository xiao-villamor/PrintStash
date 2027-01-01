"""Each target carries a photo its own way, and the text is never dropped for it."""

import base64
import hashlib
import json
from email.header import decode_header, make_header

import httpx
import pytest

from printstash_core.notifications import (
    NotificationPhoto,
    NotificationTarget,
    attach_photo,
    photo_message,
    render,
    takes_photo,
    telegram_message,
)
from printstash_core.notifications.photos import WECOM_IMAGE_BYTES

PHOTO = NotificationPhoto(b"\xff\xd8image", "image/jpeg", "ab12.jpg")
CONTEXT = {
    "event": "print_completed",
    "printer_name": "Impresora Ñ",
    "filename": "benchy.gcode",
    "model_name": "3DBenchy",
}


def _attached(target: NotificationTarget, config: dict[str, str], **context: object):
    return attach_photo(target, render(target, {**CONTEXT, **context}, config), PHOTO)


class TestAttachPhoto:
    def test_discord_shows_the_photo_inside_the_embed(self):
        request = _attached(NotificationTarget.DISCORD, {"url": "https://d/x"})

        assert request is not None and request.form is not None
        [embed] = json.loads(request.form["payload_json"])["embeds"]
        assert embed["image"] == {"url": "attachment://ab12.jpg"}
        assert embed["title"] == "✅ Print completed — Impresora Ñ"
        assert request.files == {"files[0]": ("ab12.jpg", PHOTO.content, "image/jpeg")}
        assert request.json is None

    def test_telegram_sends_the_text_as_the_caption(self):
        request = _attached(
            NotificationTarget.TELEGRAM, {"bot_token": "1:A", "chat_id": "-100"}
        )

        assert request is not None and request.form is not None
        assert request.url == "https://api.telegram.org/bot1:A/sendPhoto"
        assert request.form["chat_id"] == "-100"
        assert request.form["parse_mode"] == "HTML"
        assert "File: benchy.gcode" in request.form["caption"]
        assert request.files == {"photo": ("ab12.jpg", PHOTO.content, "image/jpeg")}

    def test_telegram_prefers_a_long_text_over_the_photo(self):
        request = _attached(
            NotificationTarget.TELEGRAM,
            {"bot_token": "1:A", "chat_id": "-100"},
            error="x" * 1100,
        )

        assert request is None

    def test_a_telegram_photo_keeps_its_buttons_as_a_form_field(self):
        keyboard = [[{"text": "Pause", "callback_data": "token"}]]
        message = telegram_message("1:A", "-100", "Paused", keyboard=keyboard)

        request = attach_photo(NotificationTarget.TELEGRAM, message, PHOTO)

        assert request is not None and request.form is not None
        assert json.loads(request.form["reply_markup"]) == {"inline_keyboard": keyboard}
        sent = httpx.Request(
            request.method, request.url, data=request.form, files=request.files
        ).read()
        assert request.form["reply_markup"].encode() in sent

    def test_a_telegram_photo_without_buttons_names_no_keyboard(self):
        request = _attached(
            NotificationTarget.TELEGRAM, {"bot_token": "1:A", "chat_id": "-100"}
        )

        assert request is not None and request.form is not None
        assert "reply_markup" not in request.form

    def test_ntfy_moves_the_text_to_a_header(self):
        request = _attached(NotificationTarget.NTFY, {"topic": "t", "token": "tk"})

        assert request is not None
        assert request.content == PHOTO.content
        assert request.headers["Content-Type"] == "image/jpeg"
        assert request.headers["Filename"] == "ab12.jpg"
        assert request.headers["Authorization"] == "Bearer tk"
        assert str(make_header(decode_header(request.headers["Message"]))) == (
            "Printer: Impresora Ñ\\nModel: 3DBenchy\\nFile: benchy.gcode"
        )

    @pytest.mark.parametrize(
        ("target", "config"),
        [
            (NotificationTarget.DISCORD, {"url": "https://d/x"}),
            (NotificationTarget.TELEGRAM, {"bot_token": "1:A", "chat_id": "-100"}),
        ],
        ids=["discord", "telegram"],
    )
    def test_the_form_names_its_own_content_type(self, target, config):
        request = _attached(target, config)

        assert request is not None
        built = httpx.Request(
            request.method,
            request.url,
            headers=request.headers,
            data=request.form,
            files=request.files,
        )
        assert built.headers["Content-Type"].startswith("multipart/form-data; boundary")

    @pytest.mark.parametrize(
        ("target", "config"),
        [
            (NotificationTarget.WEBHOOK, {"url": "https://h/x"}),
            (NotificationTarget.BARK, {"device_key": "k"}),
            (NotificationTarget.WECOM, {"url": "https://h/x"}),
            (NotificationTarget.FEISHU, {"url": "https://h/x"}),
            (NotificationTarget.DINGTALK, {"url": "https://h/x"}),
        ],
        ids=["webhook", "bark", "wecom", "feishu", "dingtalk"],
    )
    def test_a_message_that_cannot_hold_an_image_stays_text(self, target, config):
        assert _attached(target, config) is None

    def test_refuses_a_target_without_a_rule_for_photos(self):
        text = render(NotificationTarget.DISCORD, CONTEXT, {"url": "https://d/x"})

        with pytest.raises(AssertionError):
            attach_photo("pager", text, PHOTO)


class TestPhotoMessage:
    CONFIG = {"url": "https://wecom.test/x"}

    def test_wecom_receives_the_photo_on_its_own(self):
        text = render(NotificationTarget.WECOM, CONTEXT, self.CONFIG)

        request = photo_message(NotificationTarget.WECOM, text, PHOTO)

        assert request is not None
        assert request.url == text.url
        assert request.json == {
            "msgtype": "image",
            "image": {
                "base64": base64.b64encode(PHOTO.content).decode(),
                "md5": hashlib.md5(PHOTO.content, usedforsecurity=False).hexdigest(),
            },
        }

    def test_wecom_receives_no_photo_over_its_limit(self):
        text = render(NotificationTarget.WECOM, CONTEXT, self.CONFIG)
        large = NotificationPhoto(b"x" * (WECOM_IMAGE_BYTES + 1), "image/jpeg", "a.jpg")

        assert photo_message(NotificationTarget.WECOM, text, large) is None

    def test_another_target_receives_no_second_message(self):
        text = render(NotificationTarget.DISCORD, CONTEXT, self.CONFIG)

        assert photo_message(NotificationTarget.DISCORD, text, PHOTO) is None


class TestTakesPhoto:
    def test_names_the_targets_a_photo_can_reach(self):
        assert {target for target in NotificationTarget if takes_photo(target)} == {
            NotificationTarget.WEBHOOK,
            NotificationTarget.DISCORD,
            NotificationTarget.TELEGRAM,
            NotificationTarget.NTFY,
            NotificationTarget.WECOM,
        }
