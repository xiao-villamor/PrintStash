"""Unknown quota is distinct from exhausted quota; headroom applies once per volume."""

from decimal import localcontext

import pytest

from app.modules.storage.capacity_policy import CapacityPolicy


class TestCapacityPolicy:
    @pytest.mark.parametrize(
        "absolute,percent,total,expected",
        [
            pytest.param(100, 5, 1000, 100, id="byte-minimum"),
            pytest.param(10, 5, 1000, 50, id="percentage"),
            pytest.param(0, 1, 101, 2, id="fractional-byte"),
            pytest.param(10, 1.07, None, 10, id="unknown-total"),
            pytest.param(10, 1.07, 0, 10, id="empty-volume"),
            pytest.param(10, 0, 1000, 10, id="zero-percent"),
            pytest.param(0, 100, 2**53 + 1, 2**53 + 1, id="full-volume"),
        ],
    )
    def test_reserves_the_larger_headroom(self, absolute, percent, total, expected):
        policy = CapacityPolicy(absolute, percent)
        assert policy.headroom(total) == expected

    def test_allows_exact_remaining_capacity(self):
        decision = CapacityPolicy(10, 10).evaluate(
            50, available_bytes=100, reserved_bytes=40, total_bytes=100
        )
        assert decision.outcome == "allow"

    @pytest.mark.parametrize(
        "required,outcome",
        [
            pytest.param(4096, "allow", id="exact-fit"),
            pytest.param(4097, "deny", id="one-over"),
        ],
    )
    def test_enforces_decimal_headroom_at_the_write_boundary(self, required, outcome):
        policy = CapacityPolicy(1024**3, 1.07)

        decision = policy.evaluate(
            required, available_bytes=10_956_804_096, total_bytes=1_024_000_000_000
        )

        assert (decision.outcome, decision.headroom_bytes) == (outcome, 10_956_800_000)

    @pytest.mark.parametrize(
        "offset,expected",
        [
            pytest.param(-1, 10_956_800_000, id="just-below"),
            pytest.param(0, 10_956_800_000, id="integral"),
            pytest.param(1, 10_956_800_001, id="just-above"),
        ],
    )
    def test_rounds_only_fractional_bytes_up(self, offset, expected):
        policy = CapacityPolicy(1024**3, 1.07)

        with localcontext(prec=3):
            headroom = policy.headroom(1_024_000_000_000 + offset)

        assert headroom == expected

    @pytest.mark.parametrize("required,outcome", [(0, "allow"), (1, "deny")])
    def test_admits_only_zero_bytes_at_the_reserve(self, required, outcome):
        decision = CapacityPolicy(10).evaluate(
            required, available_bytes=100, reserved_bytes=90
        )
        assert decision.outcome == outcome

    def test_denies_one_byte_above_admissible_capacity(self):
        decision = CapacityPolicy(10).evaluate(
            51, available_bytes=100, reserved_bytes=40
        )
        assert decision.outcome == "deny"
        assert (
            decision.required_bytes,
            decision.available_bytes,
            decision.reserved_bytes,
            decision.headroom_bytes,
        ) == (51, 100, 40, 10)

    @pytest.mark.parametrize("available,outcome", [(None, "warn"), (0, "deny")])
    def test_distinguishes_unknown_capacity_from_zero(self, available, outcome):
        assert (
            CapacityPolicy().evaluate(1, available_bytes=available).outcome == outcome
        )

    def test_warns_when_percentage_headroom_cannot_be_measured(self):
        decision = CapacityPolicy(10, 5).evaluate(1, available_bytes=100)
        assert (decision.outcome, decision.reason) == (
            "warn",
            "capacity_total_unknown",
        )

    @pytest.mark.parametrize("percent", [-1, 101, float("nan"), float("inf")])
    def test_rejects_invalid_percentage(self, percent):
        with pytest.raises(ValueError):
            CapacityPolicy(0, percent)

    @pytest.mark.parametrize(
        "required,available,reserved,total",
        [
            pytest.param(-1, None, 0, None, id="required"),
            pytest.param(0, None, -1, None, id="reserved"),
            pytest.param(0, None, 0, -1, id="total"),
            pytest.param(0, -1, 0, None, id="available"),
        ],
    )
    def test_rejects_negative_evidence(self, required, available, reserved, total):
        with pytest.raises(ValueError):
            CapacityPolicy().evaluate(
                required,
                available_bytes=available,
                reserved_bytes=reserved,
                total_bytes=total,
            )
