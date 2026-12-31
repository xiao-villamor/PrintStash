"""E2E: notifications, end to end against contract-enforcing fakes.

This is the keystone of the E2E layer. It drives the *real* app — enable the
master switch and create channels through the public REST API — fires a real
``print_completed`` event through the same enqueue path the printer hub uses, lets
the ``notifications.deliver`` Jobs that enqueue nudged run, and asserts each fake provider received a payload it would
actually accept.

Two assertions here fail against the pre-fix renderers, which is the point:
- Telegram: the filename ``benchy_v2.gcode`` (single ``_``) makes the legacy
  Markdown body unparseable → the real Bot API (and our fake) returns 400.
- ntfy: ``_title`` contains an em-dash (``—``), which is not latin-1 and cannot
  be sent as the ``Title`` HTTP header → every ntfy send fails.
"""

from __future__ import annotations

import pytest
from sqlmodel import select

from app.db.models import (
    FileType,
    NotificationDelivery,
    NotificationDeliveryStatus,
    NotificationEventType,
    PrinterProvider,
    PrinterStatus,
    PrintJob,
    PrintJobState,
)
from app.modules.notifications import notifications
from tests.e2e._jobs import settle
from tests.factories import build_file, build_model, build_print_job, build_printer
from tests.fakes.provider_targets import ROBOT_SECRET

NOTIF_BASE = "/api/v1/notifications"
COMPLETED = NotificationEventType.PRINT_COMPLETED.value


async def _enable(api, headers) -> None:
    r = await api.put(NOTIF_BASE, json={"enabled": True}, headers=headers)
    assert r.status_code == 200, r.text


async def _create_channel(api, headers, *, name, target, config, events=(COMPLETED,)):
    r = await api.post(
        f"{NOTIF_BASE}/channels",
        json={"name": name, "target": target, "config": config, "events": list(events)},
        headers=headers,
    )
    assert r.status_code in (200, 201), r.text
    return r.json()


def _seed_completed_job(
    session, *, filename: str, printer_name: str
) -> tuple[int, PrintJob]:
    """Insert a printer + model + file + a COMPLETED PrintJob; return (printer_id, job)."""
    printer = build_printer(
        session,
        name=printer_name,
        provider=PrinterProvider.MOONRAKER,
        status=PrinterStatus.READY,
    )

    model = build_model(session, name="Benchy", slug="benchy", hash="a" * 64)
    file = build_file(
        session,
        model,
        path="/tmp/benchy.gcode",
        filename=filename,
        file_type=FileType.GCODE,
        version=1,
        size_bytes=1234,
        sha256="b" * 64,
    )

    job = build_print_job(
        session,
        file,
        printer_id=printer.id,
        printer_name=printer.name,
        remote_filename=filename,
        state=PrintJobState.COMPLETED,
        progress=1.0,
        actual_duration_s=3661,
        filament_used_g=12.3,
    )
    return printer.id, job


class TestNotificationDelivery:
    @pytest.mark.asyncio
    async def test_all_targets_deliver_a_valid_payload_for_a_real_print(
        self, api, fakes, superuser_headers, e2e_db
    ):
        """A completed print fans out to all four targets and each accepts the payload."""
        await _enable(api, superuser_headers)
        await _create_channel(
            api,
            superuser_headers,
            name="hook",
            target="webhook",
            config={"url": fakes.webhook_url},
        )
        await _create_channel(
            api,
            superuser_headers,
            name="dc",
            target="discord",
            config={"url": fakes.discord_url},
        )
        await _create_channel(
            api,
            superuser_headers,
            name="tg",
            target="telegram",
            config={"bot_token": "123:ABC", "chat_id": "42"},
        )
        await _create_channel(
            api,
            superuser_headers,
            name="nt",
            target="ntfy",
            config={"topic": "prints", "server_url": fakes.ntfy_server},
        )

        # Fire the event exactly as printer_hub does, with a realistic filename.
        printer_id, job = _seed_completed_job(
            e2e_db, filename="benchy_v2.gcode", printer_name="Voron 2.4"
        )
        enqueued = notifications.enqueue_for_event(
            e2e_db,
            NotificationEventType.PRINT_COMPLETED,
            printer_id=printer_id,
            job=job,
        )
        e2e_db.commit()
        assert enqueued == 4

        # The enqueue nudged delivery after the commit; the Jobs send for real.
        settle()

        # Every delivery succeeded (no 400 / encoding failure).
        e2e_db.expire_all()
        deliveries = e2e_db.exec(select(NotificationDelivery)).all()
        assert len(deliveries) == 4
        statuses = {d.event_type: d.status for d in deliveries}
        assert all(d.status == NotificationDeliveryStatus.SENT for d in deliveries), [
            (d.id, d.status, d.last_failure, d.last_failure_http_status)
            for d in deliveries
        ]
        assert statuses  # non-empty

        # Each fake received exactly one request.
        assert len(fakes.recorder.for_target("webhook")) == 1
        assert len(fakes.recorder.for_target("discord")) == 1
        assert len(fakes.recorder.for_target("telegram")) == 1
        assert len(fakes.recorder.for_target("ntfy")) == 1

        # Payload spot-checks against each provider's contract.
        discord = fakes.recorder.for_target("discord")[0].json
        assert "Print completed" in discord["embeds"][0]["title"]

        webhook = fakes.recorder.for_target("webhook")[0].json
        assert webhook["event"] == COMPLETED
        assert webhook["data"]["filename"] == "benchy_v2.gcode"

        ntfy = fakes.recorder.for_target("ntfy")[0]
        assert b"Voron" in (ntfy.body or b"") or "Voron" in str(ntfy.headers)

    @pytest.mark.asyncio
    async def test_every_chinese_channel_accepts_a_real_print(
        self, api, fakes, superuser_headers, e2e_db
    ):
        """A print with a Chinese name reaches Bark and three signed or plain robots."""
        await _enable(api, superuser_headers)
        configs = {
            "bark": {"device_key": "k", "server_url": fakes.bark_server},
            "wecom": {"url": fakes.robot_url("wecom")},
            "feishu": {"url": fakes.robot_url("feishu"), "secret": ROBOT_SECRET},
            "dingtalk": {"url": fakes.robot_url("dingtalk"), "secret": ROBOT_SECRET},
        }
        for target, config in configs.items():
            await _create_channel(
                api, superuser_headers, name=target, target=target, config=config
            )
        printer_id, job = _seed_completed_job(
            e2e_db, filename="小船_v2.gcode", printer_name="打印机一号"
        )

        notifications.enqueue_for_event(
            e2e_db,
            NotificationEventType.PRINT_COMPLETED,
            printer_id=printer_id,
            job=job,
        )
        e2e_db.commit()
        settle()

        e2e_db.expire_all()
        deliveries = e2e_db.exec(select(NotificationDelivery)).all()
        assert [(d.status, d.last_failure) for d in deliveries] == [
            (NotificationDeliveryStatus.SENT, None)
        ] * 4
        assert {
            target: "小船_v2.gcode" in str(fakes.recorder.for_target(target)[0].json)
            for target in configs
        } == dict.fromkeys(configs, True)

    @pytest.mark.asyncio
    async def test_a_wrong_robot_secret_is_reported_as_a_refusal(
        self, api, fakes, superuser_headers
    ):
        channel = await _create_channel(
            api,
            superuser_headers,
            name="robot",
            target="dingtalk",
            config={"url": fakes.robot_url("dingtalk"), "secret": "wrong"},
        )

        response = await api.post(
            f"{NOTIF_BASE}/channels/{channel['id']}/test", headers=superuser_headers
        )

        assert response.json() == {
            "ok": False,
            "failure": "refused",
            "http_status": None,
        }

    @pytest.mark.asyncio
    async def test_telegram_filename_with_underscore_is_accepted(
        self, api, fakes, superuser_headers, e2e_db
    ):
        """Regression: a normal filename with '_' must not break Telegram parsing."""
        await _enable(api, superuser_headers)
        await _create_channel(
            api,
            superuser_headers,
            name="tg",
            target="telegram",
            config={"bot_token": "123:ABC", "chat_id": "42"},
        )
        printer_id, job = _seed_completed_job(
            e2e_db, filename="my_part_v3.gcode", printer_name="Printer_One"
        )
        notifications.enqueue_for_event(
            e2e_db,
            NotificationEventType.PRINT_COMPLETED,
            printer_id=printer_id,
            job=job,
        )
        e2e_db.commit()

        settle()

        e2e_db.expire_all()
        d = e2e_db.exec(select(NotificationDelivery)).one()
        assert d.status == NotificationDeliveryStatus.SENT, d.last_failure

    @pytest.mark.asyncio
    async def test_ntfy_title_with_non_ascii_is_accepted(
        self, api, fakes, superuser_headers, e2e_db
    ):
        """Regression: non-latin-1 chars in the title (incl. the em-dash) must send."""
        await _enable(api, superuser_headers)
        await _create_channel(
            api,
            superuser_headers,
            name="nt",
            target="ntfy",
            config={"topic": "prints", "server_url": fakes.ntfy_server},
        )
        printer_id, job = _seed_completed_job(
            e2e_db, filename="café_ñandú.gcode", printer_name="Impresora-Ñ"
        )
        notifications.enqueue_for_event(
            e2e_db,
            NotificationEventType.PRINT_COMPLETED,
            printer_id=printer_id,
            job=job,
        )
        e2e_db.commit()

        settle()

        e2e_db.expire_all()
        d = e2e_db.exec(select(NotificationDelivery)).one()
        assert d.status == NotificationDeliveryStatus.SENT, d.last_failure
