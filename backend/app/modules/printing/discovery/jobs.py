"""The ``printing.discover`` Job: on a schedule, and when somebody looks for a printer.

The subject says what a search covers. ``search/announcements`` only listens.
``search/all`` also asks every address of the known ranges, which a schedule occurrence
does only where the administrator allowed it in the background. ``search/<range>`` asks
one range that was just allowed.
"""

from __future__ import annotations

import asyncio
import socket
from concurrent.futures import wait
from ipaddress import IPv4Network

from printstash_core.printers.dialing import dial_host_async
from printstash_core.printers.discovery import is_private_host, parse_lan_range
from sqlmodel import Session

from app.core.time import utcnow
from app.db.models import JobKind, LaneName
from app.db.session import get_session_factory
from app.modules.work import ActiveJobExists
from app.modules.work import service as work_service
from app.modules.work.async_steps import run_async, start_async
from app.modules.work.contracts import JobContext, JobDefinition, Step
from app.modules.work.sources import ScheduleSource

from . import choices, network, store
from .search import ProbePlan, SearchPlan, Sightings, search

_PREFIX = "search/"
EVERYTHING = f"{_PREFIX}all"
ANNOUNCEMENTS = f"{_PREFIX}announcements"
_STORE_EVERY_SECONDS = 1.0
_NAME_SECONDS = 3.0


def range_subject(asked: IPv4Network) -> str:
    return f"{_PREFIX}{asked}"


def request_search(session: Session, subject: str, *, owner_user_id: int | None) -> str:
    """Record a search and commit it, or join the same one already under way."""
    try:
        job_id = work_service.request(
            session,
            definition=JobKind.PRINTING_DISCOVER,
            subject_key=subject,
            owner_user_id=owner_user_id,
        )
        session.commit()
    except ActiveJobExists as exc:
        session.rollback()
        return exc.job_id
    work_service.dispatch(job_id, JobKind.PRINTING_DISCOVER)
    return job_id


async def _address_of(name: str) -> tuple[str, str] | None:
    try:
        async with asyncio.timeout(_NAME_SECONDS):
            answers = await asyncio.get_running_loop().getaddrinfo(
                await dial_host_async(name),
                None,
                family=socket.AF_INET,
                type=socket.SOCK_STREAM,
            )
    except OSError, UnicodeError:
        return None
    return name, str(answers[0][4][0])


async def _addresses_of(names: list[str]) -> dict[str, str]:
    found = await asyncio.gather(*(_address_of(name) for name in names))
    return dict(pair for pair in found if pair is not None)


def _plan(
    session: Session, subject: str, own_range: IPv4Network | None, skip: frozenset[str]
) -> SearchPlan:
    if subject == ANNOUNCEMENTS:
        return SearchPlan(listen=True, probe=None)
    requested = subject.startswith(_PREFIX)
    if requested and subject != EVERYTHING:
        asked = (parse_lan_range(subject.removeprefix(_PREFIX)),)
        return SearchPlan(listen=False, probe=ProbePlan(asked, skip))
    if not choices.may_probe(session, requested=requested):
        return SearchPlan(listen=True, probe=None)
    ranges = choices.ranges(session)
    if own_range is not None and own_range not in ranges:
        ranges = (own_range, *ranges)
    return SearchPlan(listen=True, probe=ProbePlan(ranges, skip))


def _search(ctx: JobContext) -> None:
    lan = network.current()
    sessions = get_session_factory()
    with sessions.scoped_session() as session:
        names = store.configured_names(session)
    resolved = run_async(_addresses_of(names))
    with sessions.scoped_session() as session:
        configured = store.configured_printers(session, resolved)
        known = frozenset(filter(is_private_host, configured.hosts()))
        plan = _plan(session, ctx.subject_key, lan.own_range(), known)

    sightings = Sightings()

    found: set[store.Key] = set()

    def keep_new() -> bool:
        """Store what arrived, so the open dialog fills while the search runs."""
        arrived = [
            item
            for item in sightings.take()
            if not configured.includes(
                store.provider_of(item), item.serial, item.host, item.port
            )
        ]
        if arrived:
            with sessions.scoped_session() as session:
                store.record(session, arrived, now=utcnow())
                session.commit()
        found.update((item.provider_id.value, item.identity) for item in arrived)
        return bool(arrived)

    running = start_async(search(plan, lan, sightings.report))
    try:
        while not running.done():
            wait([running], timeout=_STORE_EVERY_SECONDS)
            if keep_new():
                ctx.update(result={"found": len(found)})
            if ctx.cancelled():
                return
    finally:
        running.cancel()
    results = running.result()
    keep_new()
    with sessions.scoped_session() as session:
        store.settle(
            session,
            results,
            plan=plan,
            seen=sightings.seen(),
            configured=store.configured_printers(session, resolved),
            now=utcnow(),
        )
        session.commit()
    ctx.update(result={"found": len(found)})


def definitions() -> list[JobDefinition]:
    return [
        JobDefinition(
            name=JobKind.PRINTING_DISCOVER,
            lane=LaneName.NETWORK,
            label="Printer discovery",
            source=ScheduleSource(JobKind.PRINTING_DISCOVER, choices.schedule),
            steps=(Step(f"{JobKind.PRINTING_DISCOVER.value}.search", _search),),
            survives_restore=False,
        )
    ]
