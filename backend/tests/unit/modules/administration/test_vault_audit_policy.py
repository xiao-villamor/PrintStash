"""Defend deterministic policy calendars, comparisons, identities, and safe links."""

from datetime import UTC, date, datetime

import pytest

from app.modules.administration.vault_audit_policy import window_start
from app.modules.administration.vault_audit_results import compare


class TestVaultAuditPolicy:
    @pytest.mark.parametrize(
        ("day", "expected"),
        [
            (date(2026, 3, 8), datetime(2026, 3, 8, 7, tzinfo=UTC)),
            (date(2026, 11, 1), datetime(2026, 11, 1, 7, 30, tzinfo=UTC)),
        ],
    )
    def test_resolves_dst_wall_clock(self, day, expected):
        assert window_start(day, "02:30", "America/New_York") == expected

    def test_chooses_first_fold_occurrence(self):
        assert window_start(date(2026, 11, 1), "01:30", "America/New_York") == datetime(
            2026, 11, 1, 5, 30, tzinfo=UTC
        )

    def test_classifies_regressions(self):
        assert compare(
            {"worse": 1, "same": 2, "better": 3, "gone": 2},
            {"worse": 2, "same": 2, "better": 1, "new": 3},
        ) == {"new": 1, "worsened": 1, "unchanged": 1, "improved": 1, "resolved": 1}

    def test_skipped_calendar_date_advances_to_valid_instant(self):
        assert window_start(date(2011, 12, 30), "02:30", "Pacific/Apia") == datetime(
            2011, 12, 30, 10, tzinfo=UTC
        )

    def test_jitter_stays_within_the_window(self):
        from app.db.models import VaultAuditPolicy
        from app.modules.administration.vault_audit_policy import slot_jitter

        policy = VaultAuditPolicy(
            mode="full", revision=7, jitter_seconds=3600, window_minutes=2
        )
        assert slot_jitter(policy) == slot_jitter(policy)
        assert 0 <= slot_jitter(policy) <= 60
        policy.window_minutes = 1
        assert slot_jitter(policy) == 0

    def test_backup_identity_uses_ownership_id_not_display_reference(self):
        from app.db.models import VaultAuditFinding, VaultAuditSeverity
        from app.modules.administration.vault_audit_results import finding_identity

        finding = VaultAuditFinding(
            run_id=1,
            code="backup_corrupt",
            severity=VaultAuditSeverity.CRITICAL,
            resource_type="backup",
            resource_identifier="old-display",
            details_json='{"ownership_id":42}',
        )
        identity = finding_identity(finding)
        finding.resource_identifier = "changed-display"
        assert finding_identity(finding) == identity
        finding.details_json = '{"ownership_id":43}'
        assert finding_identity(finding) != identity

    def test_unreadable_details_identify_the_finding_by_its_reference(self):
        from app.db.models import VaultAuditFinding, VaultAuditSeverity
        from app.modules.administration.vault_audit_results import finding_identity

        damaged = VaultAuditFinding(
            run_id=1,
            code="thumbnail_missing",
            severity=VaultAuditSeverity.WARNING,
            resource_type="model",
            resource_identifier="Benchy",
            details_json="{not json",
        )
        readable = VaultAuditFinding(
            run_id=1,
            code="thumbnail_missing",
            severity=VaultAuditSeverity.WARNING,
            resource_type="model",
            resource_identifier="Benchy",
            details_json="{}",
        )

        assert finding_identity(damaged) == finding_identity(readable)

    @pytest.mark.parametrize(
        "base, expected",
        [
            (
                "https://vault.example.test/",
                "https://vault.example.test/settings?section=maintenance",
            ),
            (
                "https://secret:token@vault.example.test",
                "/settings?section=maintenance",
            ),
            ("javascript:bad", "/settings?section=maintenance"),
            (
                "https://vault.example.test?secret=token",
                "/settings?section=maintenance",
            ),
        ],
    )
    def test_notification_link_uses_safe_operator_base(
        self, monkeypatch, base, expected
    ):
        from app.core.config import _overlay
        from app.modules.notifications.notifications import maintenance_link

        monkeypatch.setitem(_overlay, "public_url", base)
        assert maintenance_link() == expected
