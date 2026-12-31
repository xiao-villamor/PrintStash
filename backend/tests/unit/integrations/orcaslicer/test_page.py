"""The tab speaks the language of OrcaSlicer and has every text it can need.

A missing text would show its internal name to the user, and only in that language.
"""

from __future__ import annotations

import json
import re

import pytest

from tests.fakes.orca_host import PACKAGE

MESSAGES = json.loads((PACKAGE / "messages.json").read_text(encoding="utf-8"))
LANGUAGES = sorted(MESSAGES)


def placeholders(text: str) -> set[str]:
    return set(re.findall(r"\{\w+\}", text))


class TestMessages:
    @pytest.mark.parametrize("language", LANGUAGES)
    def test_every_language_has_the_same_texts(self, language):
        assert MESSAGES[language].keys() == MESSAGES["en"].keys()

    @pytest.mark.parametrize("language", LANGUAGES)
    def test_every_language_fills_in_the_same_values(self, language):
        texts = MESSAGES[language]

        assert {k: placeholders(v) for k, v in texts.items()} == {
            k: placeholders(v) for k, v in MESSAGES["en"].items()
        }

    def test_every_problem_is_explained(self, orca):
        problems = {f"problem.{problem}" for problem in orca.plugin.server.Problem}

        assert problems <= MESSAGES["en"].keys()

    def test_every_state_is_named(self, orca):
        states = {f"state.{state}" for state in orca.plugin.outbox.State}

        assert states <= MESSAGES["en"].keys()


class TestLanguage:
    @pytest.mark.parametrize(
        ("orca_language", "spoken"),
        [
            pytest.param("es", "es", id="exact"),
            pytest.param("es_MX", "es", id="regional"),
            pytest.param("zh_CN", "zh_CN", id="exact-region"),
            pytest.param("zh-CN", "zh_CN", id="dash"),
            pytest.param("zh_TW", "en", id="traditional-is-not-simplified"),
            pytest.param("de", "en", id="unknown"),
            pytest.param("", "en", id="unset"),
        ],
    )
    def test_picks_the_closest_known_language(self, orca, orca_language, spoken):
        assert orca.plugin.page.language(orca_language) == spoken


class TestRender:
    @pytest.mark.parametrize("language", LANGUAGES)
    @pytest.mark.parametrize("page", ["page.html", "panel.html"])
    def test_replaces_every_slot_of_the_file(self, orca, language, page):
        assert not re.search(r"__[A-Z]+__", orca.plugin.page.render(page, language))

    def test_declares_the_language_for_dates(self, orca):
        assert '<html lang="zh-CN">' in orca.plugin.page.render("page.html", "zh_CN")
