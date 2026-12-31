"""Vault-wide reusable margin and tax settings."""

from typing import NoReturn

from fastapi import APIRouter, Depends, Query
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.core.security import require_auth, require_superuser, require_user
from app.db.models import PricingTemplate
from app.db.session import get_session
from app.schemas.production_costing import (
    PricingTemplateCreate,
    PricingTemplateRead,
    PricingTemplateUpdate,
)

router = APIRouter(prefix="/pricing-templates", tags=["pricing-templates"])


@router.get("", dependencies=[Depends(require_user)])
def list_templates(
    offset: int = Query(0, ge=0),
    limit: int = Query(51, ge=1, le=100),
    session: Session = Depends(get_session),
) -> list[PricingTemplateRead]:
    templates = session.exec(
        select(PricingTemplate)
        .order_by(col(PricingTemplate.name))
        .offset(offset)
        .limit(limit)
    ).all()
    return [
        PricingTemplateRead.model_validate(row, from_attributes=True)
        for row in templates
    ]


def _refuse_taken_name(session: Session, name: str, exc: IntegrityError) -> NoReturn:
    session.rollback()
    taken = session.exec(
        select(PricingTemplate.id).where(PricingTemplate.name == name)
    ).first()
    if taken is None:
        raise exc
    raise OperationError(
        "pricing_template_name_exists", kind=ErrorKind.CONFLICT
    ) from exc


@router.post(
    "",
    status_code=201,
    dependencies=[Depends(require_superuser), Depends(require_auth)],
)
def create_template(
    payload: PricingTemplateCreate, session: Session = Depends(get_session)
) -> PricingTemplateRead:
    template = PricingTemplate(**payload.model_dump())
    session.add(template)
    try:
        session.commit()
    except IntegrityError as exc:
        _refuse_taken_name(session, payload.name, exc)
    return PricingTemplateRead.model_validate(template, from_attributes=True)


@router.put(
    "/{template_id}",
    dependencies=[Depends(require_superuser), Depends(require_auth)],
)
def update_template(
    template_id: str,
    payload: PricingTemplateUpdate,
    session: Session = Depends(get_session),
) -> PricingTemplateRead:
    """Replace a template, unless someone else changed it since it was read."""
    expected = payload.expected
    try:
        changed = session.execute(
            update(PricingTemplate)
            .where(
                col(PricingTemplate.id) == template_id,
                col(PricingTemplate.name) == expected.name,
                col(PricingTemplate.margin_percent) == expected.margin_percent,
                col(PricingTemplate.tax_percent) == expected.tax_percent,
            )
            .values(**payload.model_dump(exclude={"expected"}))
            .returning(col(PricingTemplate.id))
        ).first()
        session.commit()
    except IntegrityError as exc:
        _refuse_taken_name(session, payload.name, exc)
    if changed is None:
        if session.get(PricingTemplate, template_id) is None:
            raise OperationError("pricing_template_not_found", kind=ErrorKind.NOT_FOUND)
        raise OperationError("pricing_template_changed", kind=ErrorKind.CONFLICT)
    return PricingTemplateRead(
        id=template_id, **payload.model_dump(exclude={"expected"})
    )


@router.delete(
    "/{template_id}",
    status_code=204,
    dependencies=[Depends(require_superuser), Depends(require_auth)],
)
def delete_template(template_id: str, session: Session = Depends(get_session)) -> None:
    template = session.get(PricingTemplate, template_id)
    if template is not None:
        session.delete(template)
        session.commit()
