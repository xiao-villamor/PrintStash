"""Printers found on the local network, for the administrator who may add them."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status
from printstash_core.printers.discovery import (
    LanRangeError,
    is_private_host,
    parse_lan_range,
    range_around,
)
from printstash_core.printers.discovery.interfaces import NetworkMode
from sqlmodel import Session, select

from app.core.http import get_or_404
from app.core.security import require_superuser
from app.core.time import utcnow
from app.db.models import DiscoveredPrinter, DiscoveryDetector, Job, JobKind, User
from app.db.session import get_session
from app.modules.printing.discovery import choices, network, store
from app.modules.printing.discovery.jobs import (
    ANNOUNCEMENTS,
    EVERYTHING,
    range_subject,
    request_search,
)
from app.modules.work.jobs import active_job_predicate
from app.schemas.printer_discovery import (
    DetectorRead,
    DiscoveredPrinterRead,
    DiscoveredPrinterUpdate,
    DiscoveryRead,
    DiscoveryScanAccepted,
    DiscoveryScanCreate,
    DiscoverySettingsRead,
    DiscoverySettingsUpdate,
)

router = APIRouter(
    prefix="/printer-discovery",
    tags=["printers"],
    dependencies=[Depends(require_superuser)],
)


def _callers_range(request: Request) -> str | None:
    """Guess the home network from the address the browser came from or asked for.

    Behind a bridge the first is often the bridge's own gateway, which says nothing.
    """
    client = None if request.client is None else request.client.host
    lan = network.current()
    for host in (client, request.url.hostname):
        if host is not None and is_private_host(host) and not lan.owns(host):
            return str(range_around(host))
    return None


def _settings(session: Session) -> DiscoverySettingsRead:
    chosen = choices.read(session)
    return DiscoverySettingsRead(
        background_enabled=chosen.background_enabled,
        cadence=chosen.cadence,
        probe_mode=chosen.probe_mode,
        ranges=[str(allowed) for allowed in choices.ranges(session)],
    )


def _candidate(row: DiscoveredPrinter) -> DiscoveredPrinterRead:
    return DiscoveredPrinterRead.model_validate(
        {**row.model_dump(), "dismissed": row.dismissed_at is not None}
    )


@router.get("", response_model=DiscoveryRead, summary="Show printers found nearby")
def read_discovery(
    request: Request, session: Session = Depends(get_session)
) -> DiscoveryRead:
    lan = network.current()
    own_range = lan.own_range()
    settings = _settings(session)
    known = own_range is not None or bool(settings.ranges)
    return DiscoveryRead(
        network_mode=lan.mode(),
        own_range=None if own_range is None else str(own_range),
        suggested_range=None if known else _callers_range(request),
        settings=settings,
        detectors=[
            DetectorRead.model_validate(row.model_dump())
            for row in session.exec(
                select(DiscoveryDetector).order_by(DiscoveryDetector.method)
            )
        ],
        active_job_id=session.exec(
            select(Job.id)
            .where(Job.kind == JobKind.PRINTING_DISCOVER, active_job_predicate())
            .limit(1)
        ).first(),
        printers=[_candidate(row) for row in store.candidates(session)],
    )


@router.post(
    "/scan",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=DiscoveryScanAccepted,
    summary="Look for printers now",
)
def start_scan(
    body: DiscoveryScanCreate,
    current_user: User = Depends(require_superuser),
    session: Session = Depends(get_session),
) -> DiscoveryScanAccepted:
    if network.current().mode() is NetworkMode.OFF:
        raise HTTPException(status_code=409, detail="discovery_off")
    subject = ANNOUNCEMENTS if body.listen_only else EVERYTHING
    if body.range is not None:
        if not choices.may_probe(session, requested=True):
            raise HTTPException(status_code=409, detail="discovery_probe_disabled")
        try:
            asked = parse_lan_range(body.range)
            choices.remember_range(session, asked)
            subject = range_subject(asked)
        except LanRangeError as exc:
            raise HTTPException(status_code=422, detail=exc.problem.value) from exc
        except choices.RangesFull as exc:
            raise HTTPException(
                status_code=409, detail="discovery_ranges_full"
            ) from exc
        session.commit()
    job_id = request_search(session, subject, owner_user_id=current_user.id)
    return DiscoveryScanAccepted(job_id=job_id)


@router.put(
    "/settings",
    response_model=DiscoverySettingsRead,
    summary="Choose when and where to look",
)
def update_settings(
    body: DiscoverySettingsUpdate, session: Session = Depends(get_session)
) -> DiscoverySettingsRead:
    try:
        choices.update(session, body)
    except LanRangeError as exc:
        raise HTTPException(status_code=422, detail=exc.problem.value) from exc
    session.commit()
    return _settings(session)


@router.patch(
    "/printers/{candidate_id}",
    response_model=DiscoveredPrinterRead,
    summary="Hide a found printer, or show it again",
)
def update_candidate(
    candidate_id: int,
    body: DiscoveredPrinterUpdate,
    session: Session = Depends(get_session),
) -> DiscoveredPrinterRead:
    row = get_or_404(
        session, DiscoveredPrinter, candidate_id, "discovered_printer_not_found"
    )
    row.dismissed_at = utcnow() if body.dismissed else None
    session.add(row)
    session.commit()
    session.refresh(row)
    return _candidate(row)
