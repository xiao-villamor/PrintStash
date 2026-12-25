from datetime import datetime
from typing import Annotated

from pydantic import AfterValidator, NaiveDatetime, PlainSerializer

from app.core.time import ensure_utc

_utc_json = PlainSerializer(ensure_utc, when_used="json")
UtcInstant = Annotated[datetime, _utc_json]
StoredUtcInstant = Annotated[NaiveDatetime, _utc_json]


def utc_input_validator(error_code: str) -> AfterValidator:
    def normalize(value: datetime) -> datetime:
        try:
            return ensure_utc(value)
        except OverflowError as exc:
            raise ValueError(error_code) from exc

    return AfterValidator(normalize)


InputInstant = Annotated[datetime, utc_input_validator("instant_out_of_range")]
VersionInstant = Annotated[datetime, utc_input_validator("version_out_of_range")]
