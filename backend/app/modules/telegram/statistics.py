"""The statistics in a chat: one picture for each topic and period."""

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from functools import partial
from itertools import batched

from sqlmodel import Session

from app.db.models import (
    BotLocale,
    TelegramAction,
    TelegramPeriod,
    TelegramTopic,
    TelegramView,
)
from app.db.models.types import FailureCategory
from app.modules.analytics.configuration import AnalyticsUnavailableReason
from app.modules.analytics.metric_catalog import CalendarGrain, MetricKind
from app.modules.notifications.bot_chats import Keyboard
from app.modules.telegram.buttons import CARD_LIFETIME, Buttons, Subject
from app.modules.telegram.charts import (
    Bar,
    Bars,
    Column,
    Columns,
    Key,
    Note,
    Picture,
    Tile,
)
from app.modules.telegram.drawing import Paint
from app.modules.telegram.figures import Figures, Report, Unavailable
from app.modules.telegram.texts import (
    money,
    month,
    number,
    percent,
    plain,
    say,
    weight,
)

_RANKED = 8
_SECOND = 5
_MOST_COLUMNS = 36
_OUTCOMES = ("completed", "failed", "cancelled")
_PAINTS = (Paint.SERIES, Paint.FAILED, Paint.CANCELLED)


@dataclass(frozen=True)
class Sheet:
    """What a picture shows about a topic, and what its caption adds."""

    tiles: Sequence[Tile]
    charts: Sequence[Columns | Bars | Note]
    remark: str | None = None


@dataclass(frozen=True)
class Asked:
    """What somebody wants to see, and how it is written for them."""

    figures: Figures
    locale: BotLocale
    period: TelegramPeriod
    currency: str

    def say(self, key: str, **values: object) -> str:
        return say(self.locale, key, **values)

    def label(self, step: date, *, among: int) -> str:
        if self.figures.span.step is CalendarGrain.DAY:
            return self.say("date.day", day=step.day, month=step.month)
        name = month(self.locale, step)
        return name if among <= 12 else f"{name} {step:%y}"


def _outcome_keys(asked: Asked) -> list[Key]:
    return [
        Key(paint, asked.say(f"outcome.{name}"))
        for paint, name in zip(_PAINTS, _OUTCOMES, strict=True)
    ]


def _single(title: str) -> list[Key]:
    return [Key(Paint.SERIES, title)]


def _columns(
    asked: Asked, found: Sequence[tuple[date, Sequence[float]]]
) -> list[Column]:
    """The steps as columns. A long history is told by years."""
    if len(found) <= _MOST_COLUMNS:
        return [
            Column(asked.label(step, among=len(found)), parts) for step, parts in found
        ]
    years: dict[int, list[float]] = {}
    for step, parts in found:
        sums = years.setdefault(step.year, [0.0] * len(parts))
        for at, part in enumerate(parts):
            sums[at] += part
    return [Column(str(year), parts) for year, parts in years.items()]


def _ranked(
    asked: Asked,
    named: Sequence[tuple[str, Sequence[float]]],
    reading: Callable[[float], str],
    shown: int = _RANKED,
) -> list[Bar]:
    """The largest first, and what has no room added up as one more."""
    ordered = sorted(
        ((name, parts) for name, parts in named if sum(parts) > 0),
        key=lambda each: -sum(each[1]),
    )
    rest = ordered[shown - 1 :]
    if len(rest) > 1:
        others = [sum(parts) for parts in zip(*(each[1] for each in rest), strict=True)]
        ordered = [*ordered[: shown - 1], (asked.say("stats.others"), others)]
    return [Bar(name, parts, reading(sum(parts))) for name, parts in ordered]


def _count(asked: Asked, value: float) -> str:
    return number(asked.locale, value, 0)


def _weights(asked: Asked, heaviest: float) -> Callable[[float], str]:
    """Every mark of an axis in the same unit."""
    if heaviest < 1:
        return lambda kilograms: f"{number(asked.locale, kilograms * 1000, 0)} g"
    return lambda kilograms: f"{plain(asked.locale, kilograms)} kg"


def _known(value: float | None, reading: Callable[[float], str]) -> str:
    return "–" if value is None else reading(value)


def _compared(asked: Asked, count: int, before: Report | None) -> str | None:
    if before is None:
        return None
    period = asked.say(f"period.{asked.period.value}")
    change = count - round(before.total(*_OUTCOMES) or 0)
    key = "stats.same" if not change else f"stats.{'more' if change > 0 else 'fewer'}"
    remark = asked.say(key, count=abs(change), period=period)
    return f"{remark[:1].upper()}{remark[1:]}"


async def _overview(asked: Asked) -> Sheet:
    figures = asked.figures
    outcomes, before, success, hours, filament = await asyncio.gather(
        figures.over_time(MetricKind.PRINT_OUTCOMES),
        figures.before(MetricKind.PRINT_OUTCOMES),
        figures.read(MetricKind.SUCCESS_RATE),
        figures.read(MetricKind.PRINT_HOURS),
        figures.read(MetricKind.PRINT_FILAMENT_KG),
    )
    count = round(outcomes.total(*_OUTCOMES) or 0)
    remark = _compared(asked, count, before)
    if count == 0:
        return Sheet([], [Note(asked.say("stats.empty"))], remark)
    tiles = [
        Tile(asked.say("stats.prints"), _count(asked, count)),
        Tile(
            asked.say("stats.success"),
            _known(success.rate("success_rate"), partial(percent, asked.locale)),
        ),
        Tile(
            asked.say("stats.hours"),
            _known(hours.total("print_hours"), partial(_count, asked)),
        ),
        Tile(
            asked.say("stats.filament"),
            _known(filament.total("filament_kg"), partial(weight, asked.locale)),
        ),
    ]
    chart = Columns(
        asked.say("stats.prints"),
        _outcome_keys(asked),
        _columns(asked, outcomes.over_time(figures.span, *_OUTCOMES)),
        partial(_count, asked),
        whole=True,
    )
    return Sheet(tiles, [chart], remark)


async def _printers(asked: Asked) -> Sheet:
    report = await asked.figures.read(MetricKind.MONTHLY_PRINTER_TOTALS)
    names = {
        row["keys"]["printer_id"]: row["keys"]["printer_name"] for row in report.rows
    }
    named = [
        (names[each] or asked.say("stats.no_printer"), parts)
        for each, parts in report.by("printer_id", *_OUTCOMES).items()
    ]
    bars = _ranked(asked, named, partial(_count, asked))
    title = asked.say("stats.by_printer")
    return _ranking(asked, Bars(title, _outcome_keys(asked), bars), "stats.empty")


async def _models(asked: Asked) -> Sheet:
    report = await asked.figures.read(MetricKind.TOP_MODELS, limit=_RANKED)
    named = [
        (report.names[str(model)], parts)
        for model, parts in report.by("model_id", "completed").items()
        if str(model) in report.names
    ]
    title = asked.say("stats.top")
    bars = _ranked(asked, named, partial(_count, asked), shown=_RANKED + 1)
    return _ranking(asked, Bars(title, _single(title), bars), "stats.empty")


def _ranking(asked: Asked, chart: Bars, empty: str) -> Sheet:
    return Sheet([], [chart if chart.bars else Note(asked.say(empty))])


async def _filament(asked: Asked) -> Sheet:
    figures = asked.figures
    used, materials = await asyncio.gather(
        figures.over_time(MetricKind.PRINT_FILAMENT_KG),
        figures.read(MetricKind.MATERIAL_CONSUMPTION),
    )
    if not used.total("filament_kg"):
        return Sheet([], [Note(asked.say("stats.no_filament"))])
    title = asked.say("stats.filament")
    named = [
        (material or asked.say("stats.no_material"), parts)
        for material, parts in materials.by("material_type", "filament_kg").items()
    ]
    by_material = asked.say("stats.by_material")
    columns = _columns(asked, used.over_time(figures.span, "filament_kg"))
    heaviest = max(sum(column.parts) for column in columns)
    return Sheet(
        [],
        [
            Columns(title, _single(title), columns, _weights(asked, heaviest)),
            Bars(
                by_material,
                _single(by_material),
                _ranked(asked, named, partial(weight, asked.locale), _SECOND),
            ),
        ],
    )


async def _failures(asked: Asked) -> Sheet:
    figures = asked.figures
    causes, places, success, waste = await asyncio.gather(
        figures.read(MetricKind.FAILURES_BY_CATEGORY),
        figures.read(MetricKind.FAILURES_BY_PRINTER),
        figures.read(MetricKind.SUCCESS_RATE),
        figures.read(MetricKind.FAILED_WASTE),
    )
    failed = causes.total("failed")
    if not failed:
        return Sheet([], [Note(asked.say("stats.no_failures"))])
    grams = waste.total("measured_grams", "estimated_grams")
    good = success.rate("success_rate")
    tiles = [
        Tile(asked.say("outcome.failed"), _count(asked, failed)),
        Tile(
            asked.say("stats.failing"),
            _known(None if good is None else 1 - good, partial(percent, asked.locale)),
        ),
        Tile(
            asked.say("stats.wasted"),
            _known(
                None if grams is None else grams / 1000, partial(weight, asked.locale)
            ),
        ),
    ]
    why = asked.say("stats.why")
    named = [
        (asked.say(f"failure.{FailureCategory(cause or 'unknown').value}"), parts)
        for cause, parts in causes.by("failure_category", "failed").items()
    ]
    key = [Key(Paint.FAILED, asked.say("outcome.failed"))]
    charts = [Bars(why, key, _ranked(asked, named, partial(_count, asked), _SECOND))]
    where = [
        (places.names.get(str(printer), asked.say("stats.no_printer")), parts)
        for printer, parts in places.by("printer_id", "failed").items()
    ]
    if len(where) > 1:
        bars = _ranked(asked, where, partial(_count, asked), _SECOND)
        charts.append(Bars(asked.say("stats.where"), key, bars))
    return Sheet(tiles, charts)


async def _costs(asked: Asked) -> Sheet:
    figures = asked.figures
    spent, each, waste = await asyncio.gather(
        figures.over_time(MetricKind.PRINT_COST),
        figures.read(MetricKind.COST_PER_COMPLETED_PRINT),
        figures.read(MetricKind.FAILED_WASTE),
    )
    total = spent.total("total_cost")
    if not total:
        return Sheet([], [Note(asked.say("stats.no_costs"))])
    lost = waste.where("waste_currency", None, asked.currency)
    price = partial(money, asked.locale, code=asked.currency)
    title = asked.say("stats.cost")
    return Sheet(
        [
            Tile(title, price(total)),
            Tile(
                asked.say("stats.cost_each"), _known(each.rate("cost_per_print"), price)
            ),
            Tile(
                asked.say("stats.cost_lost"),
                _known(lost.total("recorded_cost", "estimated_cost"), price),
            ),
        ],
        [
            Columns(
                title,
                _single(title),
                _columns(asked, spent.over_time(figures.span, "total_cost")),
                partial(price, short=True),
            )
        ],
    )


_TOPICS: Mapping[TelegramTopic, Callable[[Asked], Awaitable[Sheet]]] = {
    TelegramTopic.OVERVIEW: _overview,
    TelegramTopic.PRINTERS: _printers,
    TelegramTopic.MODELS: _models,
    TelegramTopic.FILAMENT: _filament,
    TelegramTopic.FAILURES: _failures,
    TelegramTopic.COSTS: _costs,
}


async def read(asked: Asked, topic: TelegramTopic) -> tuple[Picture, str]:
    """The picture of a topic, and what to say below. Raises ``Unavailable``."""
    sheet = await _TOPICS[topic](asked)
    title = asked.say(f"topic.{topic.value}")
    period = asked.say(f"period.{asked.period.value}")
    return Picture(title, period, sheet.tiles, sheet.charts), sheet.remark or ""


def choices(
    session: Session,
    chat_id: int,
    locale: BotLocale,
    topic: TelegramTopic,
    period: TelegramPeriod,
) -> Keyboard:
    """A button for each period. A group has no keys below, so topics have some too."""
    buttons = Buttons(
        session, locale, Subject(chat_id, TelegramView.PAGE), CARD_LIFETIME
    )

    def choice(key: str, to: TelegramTopic, over: TelegramPeriod) -> dict[str, str]:
        return buttons.button(
            TelegramAction.SHOW_STATISTICS,
            label=say(locale, key),
            subject=Subject(chat_id, TelegramView.PAGE, topic=to, period=over),
            main=(to, over) == (topic, period),
        )

    periods = [choice(f"span.{each.value}", topic, each) for each in TelegramPeriod]
    if chat_id > 0:
        return [periods]
    topics = [choice(f"topic.{each.value}", each, period) for each in TelegramTopic]
    return [periods, *(list(row) for row in batched(topics, 3, strict=False))]


def unavailable(locale: BotLocale, why: Unavailable) -> str:
    preparing = why.reason is AnalyticsUnavailableReason.REBUILDING
    return say(locale, "stats.preparing" if preparing else "stats.none")
