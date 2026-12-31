"""Reads and writes lists of steps the way OrcaSlicer writes them into a preset.

The plugin edits a value that may hold the steps of other plugins. Losing one, or
splitting a name with a space, would silently turn off somebody else's plugin.
"""

from __future__ import annotations

import pytest

LISTS = [
    pytest.param("", [], id="nothing"),
    pytest.param("Dimmer", ["Dimmer"], id="one-plain-word"),
    pytest.param(
        '"Save to PrintStash";Dimmer', ["Save to PrintStash", "Dimmer"], id="quoted"
    ),
    pytest.param('"a;b"', ["a;b"], id="separator-inside"),
    pytest.param(r'"say \"hi\""', ['say "hi"'], id="quote-inside"),
    pytest.param(r'"C:\\x\ny"', ["C:\\x\ny"], id="escapes"),
]


class TestSplitValues:
    @pytest.mark.parametrize(("written", "values"), LISTS)
    def test_reads_what_orca_wrote(self, orca, written, values):
        assert orca.plugin.orca_text.split_values(written) == values

    def test_drops_empty_entries(self, orca):
        assert orca.plugin.orca_text.split_values('; "" ;Dimmer') == ["Dimmer"]

    def test_refuses_an_unfinished_quote(self, orca):
        with pytest.raises(ValueError, match="preset values"):
            orca.plugin.orca_text.split_values('"Save to')


class TestJoinValues:
    @pytest.mark.parametrize(("written", "values"), LISTS)
    def test_writes_it_as_orca_does(self, orca, written, values):
        assert orca.plugin.orca_text.join_values(values) == written
