"""The options of a Bambu start: only what someone chose, in the form it reads.

An option nobody chose is left out, so the printer decides it as it did before.
A chosen one is a boolean, and on newer models also a number: without the number
they calibrate anyway. A model is never offered an option it has no sensor for.
"""

import json

import pytest

from printstash_core.printers.bambu import BambuClient
from printstash_core.printers.bambu_families import start_options
from printstash_core.printers.bambu_feeds import ProjectFeeds
from printstash_core.printers.bambu_start_options import StartOption
from printstash_core.printers.models import BambuConfig, ProviderError

from .test_safe_start import StartSession, _sent_project

FIELDS = {
    "bed_leveling",
    "auto_bed_leveling",
    "flow_cali",
    "extrude_cali_flag",
    "timelapse",
    "layer_inspect",
}


async def _started(prefix, options):
    wire = StartSession("IDLE", report={"ams": {"ams": []}})
    client = BambuClient(
        BambuConfig("192.0.2.10", f"{prefix}00A000000000", "test-code"),
        mqtt_client_factory=lambda: wire,
    )
    feeds = ProjectFeeds(1, 1, options=options)
    await client.start_project("cube.3mf", 1, "1742", feeds=feeds)
    sent = _sent_project(wire)
    return {key: value for key, value in sent.items() if key in FIELDS}


class TestStartProject:
    @pytest.mark.asyncio
    async def test_leaves_every_option_to_the_printer(self):
        assert await _started("22E", {}) == {}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("enabled", [True, False])
    @pytest.mark.parametrize(
        ("option", "logical", "numeric"),
        [
            (StartOption.BED_LEVELLING, "bed_leveling", "auto_bed_leveling"),
            (StartOption.FLOW_CALIBRATION, "flow_cali", "extrude_cali_flag"),
        ],
    )
    async def test_sends_a_calibration_in_both_forms(
        self, option, logical, numeric, enabled
    ):
        sent = json.dumps(await _started("22E", {option: enabled}))
        assert json.loads(sent) == {logical: enabled, numeric: int(enabled)}
        assert f'"{logical}": {json.dumps(enabled)}' in sent

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("option", "field"),
        [
            (StartOption.TIMELAPSE, "timelapse"),
            (StartOption.FIRST_LAYER_INSPECTION, "layer_inspect"),
        ],
    )
    async def test_sends_the_other_options_as_booleans(self, option, field):
        assert await _started("00M", {option: True}) == {field: True}

    @pytest.mark.asyncio
    async def test_refuses_an_option_the_model_lacks(self):
        with pytest.raises(ProviderError) as refused:
            await _started("01P", {StartOption.FLOW_CALIBRATION: True})
        assert refused.value.code == "start_option_unsupported"


class TestStartOptions:
    @pytest.mark.parametrize(
        ("prefix", "missing"),
        [
            *((prefix, set()) for prefix in ("00M", "00W", "03W")),
            *(
                (prefix, {StartOption.FIRST_LAYER_INSPECTION})
                for prefix in ("030", "039", "22E", "093")
            ),
            *(
                (
                    prefix,
                    {StartOption.FLOW_CALIBRATION, StartOption.FIRST_LAYER_INSPECTION},
                )
                for prefix in ("01S", "01P", "26A")
            ),
        ],
    )
    def test_lists_what_a_model_can_do(self, prefix, missing):
        assert start_options(f"{prefix}00A000000000") == set(StartOption) - missing

    @pytest.mark.parametrize("prefix", ["094", "ZZZ"])
    def test_offers_nothing_on_a_model_that_cannot_start(self, prefix):
        assert start_options(f"{prefix}00A000000000") == frozenset()
