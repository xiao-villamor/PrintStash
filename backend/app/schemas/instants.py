from datetime import datetime
from typing import Annotated

from pydantic import AfterValidator, NaiveDatetime, PlainSerializer

from app.core.time import ensure_utc

_utc_json = PlainSerializer(ensure_utc, when_used="json")
UtcInstant = Annotated[datetime, _utc_json]
StoredUtcInstant = Annotated[NaiveDatetime, _utc_json]


def _version_instant(value: datetime) -> datetime:
    try:
        return ensure_utc(value)
    except OverflowError as exc:
        raise ValueError("version_out_of_range") from exc


VersionInstant = Annotated[datetime, AfterValidator(_version_instant)]
