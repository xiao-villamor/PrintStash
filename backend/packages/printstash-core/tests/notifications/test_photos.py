"""Each target carries a photo its own way, and the text is never dropped for it."""

import json
from email.header import decode_header, make_header

import httpx
import pytest

from printstash_core.notifications import (
    NotificationPhoto,
    NotificationTarget,
    attach_photo,
    render,
)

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

    def test_a_webhook_carries_no_image(self):
        assert _attached(NotificationTarget.WEBHOOK, {"url": "https://h/x"}) is None
