"""Every language says the same things, about everything the bot can say."""

import re
import string

import pytest
from printstash_core.notifications import PrinterNeed
from printstash_core.printers import PrintStage
from printstash_core.printers.bambu_faults import FaultCause

from app.db.models import (
    BotLocale,
    NotificationEventType,
    PrinterStatus,
    TelegramAction,
    TelegramPeriod,
    TelegramTopic,
)
from app.modules.telegram.buttons import CONFIRMED_FIRST, READING
from app.modules.telegram.texts import (
    COMMANDS,
    MENU,
    catalogue,
    command_names,
    duration,
    menu,
    menu_names,
    money,
    names_menu,
    number,
    percent,
    plain,
    print_name,
    say,
    topics_menu,
    weight,
)

ENGLISH = catalogue(BotLocale.ENGLISH)
ACTING = [action for action in TelegramAction if action not in READING]


def _values(text: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(text) if name}


@pytest.mark.parametrize("locale", BotLocale)
class TestEveryLanguage:
    def test_says_the_same_things_as_english(self, locale: BotLocale) -> None:
        assert catalogue(locale).keys() == ENGLISH.keys()

    def test_names_the_same_values(self, locale: BotLocale) -> None:
        texts = catalogue(locale)
        assert {key: _values(texts[key]) for key in texts} == {
            key: _values(text) for key, text in ENGLISH.items()
        }

    def test_fits_where_telegram_shows_it(self, locale: BotLocale) -> None:
        texts = catalogue(locale)
        toasts = [text for key, text in texts.items() if key.startswith("refused.")]
        assert max(map(len, toasts)) <= 200

    def test_has_commands_telegram_takes(self, locale: BotLocale) -> None:
        names = [say(locale, f"name.{name}") for name in COMMANDS]
        assert all(re.fullmatch(r"[a-z0-9_]{1,32}", name) for name in names)
        assert [command_names()[name] for name in names] == list(COMMANDS)

    def test_has_keys_that_ask_for_what_they_say(self, locale: BotLocale) -> None:
        words = [key["text"] for row in menu(locale) for key in row]
        asked = [menu_names()[word.casefold()] for word in words]
        assert asked == [(name, None) for name in MENU]

    def test_has_keys_for_each_topic(self, locale: BotLocale) -> None:
        words = [key["text"] for row in topics_menu(locale) for key in row]
        asked = [menu_names()[word.casefold()] for word in words]
        topics = [("topic", topic.value) for topic in TelegramTopic]
        assert asked == [*topics, ("back", None)]

    def test_says_a_period_in_few_letters(self, locale: BotLocale) -> None:
        spans = [say(locale, f"span.{period.value}") for period in TelegramPeriod]
        assert max(map(len, spans)) <= 8

    def test_has_twelve_months(self, locale: BotLocale) -> None:
        assert len(say(locale, "date.months").split()) == 12

    def test_needs_no_escaping(self, locale: BotLocale) -> None:
        assert not [
            text for text in catalogue(locale).values() if set(text) & set("<>&")
        ]


class TestNothingIsWithoutWords:
    @pytest.mark.parametrize("event", NotificationEventType)
    def test_an_event_has_a_title(self, event: NotificationEventType) -> None:
        if event is not NotificationEventType.PRINTER_NEEDS_YOU:
            assert ENGLISH[f"title.{event.value}"]

    @pytest.mark.parametrize("need", PrinterNeed)
    def test_a_need_has_a_title(self, need: PrinterNeed) -> None:
        assert ENGLISH[f"title.{need.value}"]

    def test_every_cause_of_a_pause_has_a_line(self) -> None:
        from app.modules.printing.needs_you import _CAUSES

        causes = {PrintStage(stage).value for stage in _CAUSES}
        causes |= {fault.value for fault in FaultCause}
        assert {f"cause.{cause}" for cause in causes} == {
            key for key in ENGLISH if key.startswith("cause.")
        }

    @pytest.mark.parametrize("status", PrinterStatus)
    def test_a_printer_state_has_a_word(self, status: PrinterStatus) -> None:
        assert ENGLISH[f"state.{status.value}"]

    @pytest.mark.parametrize("action", TelegramAction)
    def test_a_button_has_a_label(self, action: TelegramAction) -> None:
        assert ENGLISH[f"button.{action.value}"]

    @pytest.mark.parametrize("action", ACTING)
    def test_an_action_says_what_it_did(self, action: TelegramAction) -> None:
        assert ENGLISH[f"done.{action.value}"]

    @pytest.mark.parametrize("action", sorted(CONFIRMED_FIRST))
    def test_a_confirmed_action_asks_first(self, action: TelegramAction) -> None:
        assert ENGLISH[f"ask.{action.value}"] and ENGLISH[f"confirm.{action.value}"]

    @pytest.mark.parametrize("command", COMMANDS)
    def test_a_command_has_a_description(self, command: str) -> None:
        assert ENGLISH[f"command.{command}"]


class TestDuration:
    @pytest.mark.parametrize(
        ("seconds", "said"),
        [
            (10, "1 min"),
            (59 * 60, "59 min"),
            (3660, "1 h 1 min"),
            (90000, "25 h 0 min"),
        ],
    )
    def test_reads_as_a_clock(self, seconds: int, said: str) -> None:
        assert duration(BotLocale.ENGLISH, seconds) == said

    def test_speaks_the_language(self) -> None:
        assert duration(BotLocale.CHINESE, 3660) == "1 小时 1 分钟"


class TestSaying:
    def test_a_missing_value_is_an_error(self) -> None:
        with pytest.raises(KeyError):
            say(BotLocale.ENGLISH, "line.next")


class TestNumbers:
    @pytest.mark.parametrize(
        ("locale", "said"),
        [
            (BotLocale.ENGLISH, "1,234.5"),
            (BotLocale.SPANISH, "1.234,5"),
            (BotLocale.FRENCH, "1\u202f234,5"),
            (BotLocale.JAPANESE, "1,234.5"),
        ],
    )
    def test_read_as_the_language_writes_them(
        self, locale: BotLocale, said: str
    ) -> None:
        assert number(locale, 1234.5, 1) == said

    @pytest.mark.parametrize(
        ("value", "said"),
        [(2.0, "2"), (0.5, "0.5"), (0.125, "0.125"), (1 / 3, "0.333")],
    )
    def test_an_axis_shows_only_the_decimals_it_needs(
        self, value: float, said: str
    ) -> None:
        assert plain(BotLocale.ENGLISH, value) == said

    def test_a_little_filament_is_in_grams(self) -> None:
        assert weight(BotLocale.ENGLISH, 0.25) == "250\u00a0g"
        assert weight(BotLocale.SPANISH, 1.25) == "1,2\u00a0kg"

    def test_a_share_is_a_percentage(self) -> None:
        assert percent(BotLocale.ENGLISH, 0.756) == "76%"
        assert percent(BotLocale.GERMAN, 0.756) == "76\u00a0%"


class TestMoney:
    @pytest.mark.parametrize(
        ("locale", "code", "said"),
        [
            (BotLocale.ENGLISH, "USD", "$1,234.50"),
            (BotLocale.SPANISH, "EUR", "1.234,50\u00a0€"),
            (BotLocale.JAPANESE, "JPY", "¥1,234"),
            (BotLocale.ENGLISH, "CHF", "1,234.50\u00a0CHF"),
        ],
    )
    def test_is_in_the_currency_of_the_vault(
        self, locale: BotLocale, code: str, said: str
    ) -> None:
        assert money(locale, 1234.5, code=code) == said

    def test_a_short_one_drops_empty_decimals(self) -> None:
        assert money(BotLocale.ENGLISH, 200, code="USD", short=True) == "$200"


class TestPrintName:
    @pytest.mark.parametrize(
        ("name", "said"),
        [
            ("Vase.gcode", "Vase"),
            ("Vase.gcode.3mf", "Vase"),
            ("Vase.BGCODE", "Vase"),
            ("v2.1 bracket", "v2.1 bracket"),
            (".gcode", ".gcode"),
        ],
    )
    def test_is_the_name_without_the_ending(self, name: str, said: str) -> None:
        assert print_name(name) == said


class TestNamesMenu:
    def test_has_a_key_for_each_printer(self) -> None:
        rows = names_menu(BotLocale.ENGLISH, ["Voron", "Prusa", "K1"])
        assert [[key["text"] for key in row] for row in rows] == [
            ["Voron", "Prusa"],
            ["K1"],
            ["Back"],
        ]


class TestMenuNames:
    def test_no_word_asks_for_two_things(self) -> None:
        words = [
            (say(locale, key).casefold(), asked)
            for locale in BotLocale
            for key, asked in [
                *((f"menu.{name}", name) for name in (*MENU, "back")),
                *(
                    (f"topic.{each.value}", f"topic {each.value}")
                    for each in TelegramTopic
                ),
            ]
        ]
        meanings: dict[str, set[str]] = {}
        for word, asked in words:
            meanings.setdefault(word, set()).add(asked)
        assert not {word: found for word, found in meanings.items() if len(found) > 1}
