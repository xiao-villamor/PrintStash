"""The figures a chat shows are the ones the web shows to the same person."""

from datetime import timedelta
from pathlib import Path

import pytest
from pydantic import SecretStr
from sqlmodel import Session

from app.core.config import _overlay
from app.core.time import utcnow
from app.db.models import (
    BotLocale,
    JobKind,
    PrintJobState,
    TelegramBot,
    TelegramChat,
    TelegramPeriod,
    TelegramTopic,
    User,
)
from app.modules.analytics.configuration import AnalyticsUnavailableReason
from app.modules.telegram import charts, statistics
from app.modules.telegram.figures import Unavailable
from app.modules.telegram.links import Person
from app.modules.telegram.pages import Pages
from app.modules.work import nudge
from tests.factories import (
    a_gcode_artifact,
    build_print_job,
    build_printer,
    build_telegram_chat,
    build_user,
)
from tests.fakes.telegram_bot import TelegramWorld
from tests.integration.modules.telegram.conftest import Api, Hear

pytestmark = pytest.mark.asyncio


@pytest.fixture
def boss(db_session: Session) -> User:
    return build_user(db_session, "boss", superuser=True)


@pytest.fixture(autouse=True)
def chat(db_session: Session, bot: TelegramBot, boss: User) -> TelegramChat:
    return build_telegram_chat(db_session, boss, chat_id=70)


@pytest.fixture
def analytics(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setitem(_overlay, "data_root", tmp_path)
    monkeypatch.setitem(
        _overlay, "analytics_url", SecretStr("duckdb:///analytics.duckdb")
    )


def _project(work_engine) -> None:
    nudge(JobKind.ANALYTICS_PROJECT)
    work_engine.drain()


def _person(user: User) -> Person:
    return Person(
        user_id=user.id,
        username=user.username,
        is_superuser=user.is_superuser,
        auth_version=user.auth_version,
        locale=BotLocale.ENGLISH,
    )


@pytest.fixture
def prints(db_session: Session, analytics: None, work_engine) -> None:
    printer, vase = build_printer(db_session), a_gcode_artifact(db_session, "Vase")
    for state, days, count in (
        (PrintJobState.COMPLETED, 1, 3),
        (PrintJobState.FAILED, 2, 1),
        (PrintJobState.COMPLETED, 10, 2),
        (PrintJobState.COMPLETED, 90, 4),
    ):
        ended = utcnow() - timedelta(days=days)
        for _ in range(count):
            build_print_job(
                db_session,
                vase,
                printer=printer,
                state=state,
                started_at=ended - timedelta(hours=2),
                finished_at=ended,
                created_at=ended,
                actual_duration_s=7200,
                filament_used_g=100,
                filament_g_effective=100,
            )
    _project(work_engine)


@pytest.fixture
def pictures(monkeypatch: pytest.MonkeyPatch) -> list[charts.Picture]:
    """What was drawn, in order."""
    drawn: list[charts.Picture] = []
    draw = charts.draw

    def keep(picture: charts.Picture) -> bytes:
        drawn.append(picture)
        return draw(picture)

    monkeypatch.setattr(charts, "draw", keep)
    return drawn


async def _open(world: TelegramWorld, hear: Hear) -> None:
    world.write("Statistics", sender=70)
    await hear()


@pytest.mark.usefixtures("prints")
class TestStatistics:
    async def test_open_on_the_last_week(
        self, world: TelegramWorld, hear: Hear, pictures: list[charts.Picture]
    ) -> None:
        await _open(world, hear)
        (picture,) = pictures
        assert (picture.title, picture.aside) == ("Overview", "7 days")
        assert [tile.value for tile in picture.tiles] == ["4", "75%", "6", "300\u00a0g"]
        chart = picture.charts[0]
        assert isinstance(chart, charts.Columns) and len(chart.columns) == 7
        assert "2 more than the 7 days before" in world.last.text
        assert world.last.photo is not None
        assert world.last.labels == ["7 days", "30 days", "1 year", "All"]

    async def test_the_keys_below_become_the_topics(
        self, world: TelegramWorld, hear: Hear
    ) -> None:
        await _open(world, hear)
        keys, _figures = world.messages
        assert keys.menu == [
            "Overview",
            "By printer",
            "By model",
            "Filament",
            "Failures",
            "Costs",
            "Back",
        ]

    async def test_a_topic_keeps_the_period_of_the_same_message(
        self, world: TelegramWorld, hear: Hear, pictures: list[charts.Picture]
    ) -> None:
        await _open(world, hear)
        world.press(world.last, "30 days", sender=70)
        await hear()
        world.write("By model", sender=70)
        await hear()
        chart = pictures[-1].charts[0]
        assert isinstance(chart, charts.Bars)
        assert [(bar.name, bar.reading) for bar in chart.bars] == [("Vase", "5")]
        assert world.last.blue == ["30 days"] and len(world.messages) == 2

    async def test_a_topic_after_something_else_is_a_new_message(
        self, world: TelegramWorld, hear: Hear
    ) -> None:
        await _open(world, hear)
        keys, figures = world.messages
        world.write("/queue", sender=70)
        world.write("Costs", sender=70)
        await hear()
        assert world.messages[0] is keys and len(world.messages) == 2
        assert world.last is not figures and world.last.photo is not None

    async def test_a_topic_after_a_notice_is_below_it(
        self, world: TelegramWorld, hear: Hear, pictures: list[charts.Picture]
    ) -> None:
        await _open(world, hear)
        world.press(world.last, "30 days", sender=70)
        await hear()
        notice = world.show(70, "Print completed", [], None)
        world.write("Costs", sender=70)
        await hear()
        keys, above, figures = world.messages
        assert keys.menu and above is notice and figures.photo is not None
        assert pictures[-1].aside == "30 days"
        world.write("Failures", sender=70)
        await hear()
        assert world.messages == [keys, notice, figures] and figures.edits == 1

    async def test_back_takes_the_figures_away(
        self, world: TelegramWorld, hear: Hear
    ) -> None:
        await _open(world, hear)
        world.write("Back", sender=70)
        await hear()
        assert [message.text for message in world.messages] == ["Main menu"]

    async def test_deleted_figures_are_sent_again(
        self, world: TelegramWorld, hear: Hear
    ) -> None:
        await _open(world, hear)
        world.messages.clear()
        world.write("Failures", sender=70)
        await hear()
        assert world.last.photo is not None

    async def test_a_group_has_its_topics_in_the_message(
        self,
        db_session: Session,
        world: TelegramWorld,
        hear: Hear,
        pictures: list[charts.Picture],
    ) -> None:
        group = build_telegram_chat(db_session)
        world.write("/stats", sender=70, chat=group.chat_id)
        await hear()
        world.press(world.last, "By printer", sender=70)
        await hear()
        assert pictures[-1].title == "By printer"
        assert world.last.blue == ["7 days", "By printer"]
        assert len(world.messages) == 1

    @pytest.mark.parametrize("topic", TelegramTopic)
    async def test_every_choice_has_a_picture(
        self,
        world: TelegramWorld,
        printstash: Api,
        boss: User,
        topic: TelegramTopic,
    ) -> None:
        for period in TelegramPeriod:
            page = await Pages(printstash).of_statistics(
                _person(boss), 70, topic, period
            )
            assert len(page.photos) == 1

    async def test_failures_say_what_was_lost(
        self, world: TelegramWorld, hear: Hear, pictures: list[charts.Picture]
    ) -> None:
        await _open(world, hear)
        world.write("Failures", sender=70)
        await hear()
        values = {tile.label: tile.value for tile in pictures[-1].tiles}
        assert values["Failed"] == "1" and values["Failure rate"] == "25%"
        assert values["Filament lost"] == "100\u00a0g"


@pytest.mark.usefixtures("analytics")
class TestLargeWorkshop:
    """More printers, years and causes than one picture has room for."""

    @pytest.fixture
    def draw(self, printstash: Api, boss: User, pictures: list[charts.Picture]):
        async def run(topic: TelegramTopic) -> charts.Picture:
            await Pages(printstash).of_statistics(
                _person(boss), 70, topic, TelegramPeriod.ALL_TIME
            )
            return pictures[-1]

        return run

    @pytest.fixture
    def printed(self, db_session: Session):
        vase = a_gcode_artifact(db_session, "Vase")

        def build(count: int, *, days: int = 1, **fields: object) -> None:
            ended = utcnow() - timedelta(days=days)
            printer = build_printer(db_session)
            for _ in range(count):
                build_print_job(
                    db_session,
                    vase,
                    printer=printer,
                    started_at=ended - timedelta(hours=1),
                    finished_at=ended,
                    created_at=ended,
                    **({"state": PrintJobState.COMPLETED} | fields),
                )

        return build

    async def test_a_long_history_is_told_by_years(
        self, printed, draw, work_engine
    ) -> None:
        printed(2, days=5 * 366)
        printed(1)
        _project(work_engine)

        picture = await draw(TelegramTopic.OVERVIEW)

        chart = picture.charts[0]
        assert isinstance(chart, charts.Columns)
        first, last = chart.columns[0], chart.columns[-1]
        assert (int(last.label) - int(first.label)) == len(chart.columns) - 1 >= 5
        assert sum(sum(column.parts) for column in chart.columns) == 3

    async def test_the_printers_without_room_are_added_up(
        self, printed, draw, work_engine
    ) -> None:
        for count in (9, 8, 7, 6, 5, 4, 3, 2, 1):
            printed(count)
        _project(work_engine)

        picture = await draw(TelegramTopic.PRINTERS)

        chart = picture.charts[0]
        assert isinstance(chart, charts.Bars)
        assert [bar.reading for bar in chart.bars] == list("98765433")
        assert chart.bars[-1].name == "Others"

    async def test_failures_say_which_printers_failed(
        self, printed, draw, work_engine
    ) -> None:
        printed(2, state=PrintJobState.FAILED)
        printed(1, state=PrintJobState.FAILED)
        _project(work_engine)

        picture = await draw(TelegramTopic.FAILURES)

        where = picture.charts[1]
        assert isinstance(where, charts.Bars)
        assert [bar.reading for bar in where.bars] == ["2", "1"]

    async def test_costs_add_up_what_the_prints_cost(
        self, printed, draw, work_engine
    ) -> None:
        printed(2, cost=1.5)
        _project(work_engine)

        picture = await draw(TelegramTopic.COSTS)

        assert picture.tiles[0].value.endswith("3.00")
        assert isinstance(picture.charts[0], charts.Columns)

    @pytest.mark.parametrize("topic", TelegramTopic)
    async def test_a_topic_without_prints_says_so(
        self, draw, work_engine, topic: TelegramTopic
    ) -> None:
        _project(work_engine)

        picture = await draw(topic)

        assert picture.tiles == []
        assert [type(chart) for chart in picture.charts] == [charts.Note]


class TestWithoutFigures:
    async def test_says_when_statistics_are_off(
        self, world: TelegramWorld, hear: Hear
    ) -> None:
        await _open(world, hear)
        assert world.last.text == _said(AnalyticsUnavailableReason.DISABLED)
        assert not any(message.menu for message in world.messages)

    @pytest.mark.usefixtures("analytics")
    async def test_says_when_they_are_being_prepared(
        self, world: TelegramWorld, hear: Hear
    ) -> None:
        await _open(world, hear)
        assert world.last.text == _said(AnalyticsUnavailableReason.REBUILDING)


def _said(reason: AnalyticsUnavailableReason) -> str:
    why = Unavailable(reason)
    return statistics.unavailable(BotLocale.ENGLISH, why)
