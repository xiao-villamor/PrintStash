"""Find indexed words one edit from a token without reading the vocabulary."""

from __future__ import annotations

import json

from printstash_core.search.names import LEADING_CHARS, nearby_spellings
from sqlalchemy import text
from sqlmodel import Session

LAST_CHARACTER = "\U0010ffff"

_SQLITE_NEARBY = text("""
WITH RECURSIVE
gap(prefix, suffix) AS (
    SELECT json_extract(value, '$[0]'), json_extract(value, '$[1]')
    FROM json_each(:gaps)
),
step(prefix, seen) AS (
    SELECT prefix, (
        SELECT min(term) FROM search_lexical_terms
        WHERE term > prefix AND term < prefix || :last
    )
    FROM (SELECT DISTINCT prefix FROM gap)
    UNION ALL
    SELECT prefix, (
        SELECT min(term) FROM search_lexical_terms
        WHERE term > prefix || substr(seen, length(prefix) + 1, 1) || :last
          AND term < prefix || :last
    )
    FROM step WHERE seen IS NOT NULL
),
spelling(word) AS (
    SELECT value FROM json_each(:words)
    UNION
    SELECT step.prefix || substr(seen, length(step.prefix) + 1, 1) || gap.suffix
    FROM step JOIN gap ON gap.prefix = step.prefix
    WHERE seen IS NOT NULL
)
SELECT term FROM search_lexical_terms
WHERE term IN (SELECT word FROM spelling)
ORDER BY term
""")

_POSTGRESQL_NEARBY = text("""
SELECT term FROM search_lexical_terms
WHERE term = ANY(CAST(:words AS varchar[]))
UNION
SELECT term FROM search_lexical_terms
WHERE starts_with(term, :lead) AND term LIKE ANY(CAST(:patterns AS varchar[]))
ORDER BY term
""")


def nearby_terms(session: Session, token: str) -> tuple[str, ...]:
    """Return the token and its single edits that any indexed passage contains.

    The result ignores access. A caller must authorize the passages it reads
    with these words and must not show the words themselves.
    """
    spellings = nearby_spellings(token)
    if session.get_bind().dialect.name == "sqlite":
        statement = _SQLITE_NEARBY.bindparams(
            words=json.dumps(spellings.words),
            gaps=json.dumps([(gap.prefix, gap.suffix) for gap in spellings.gaps]),
            last=LAST_CHARACTER,
        )
    else:
        statement = _POSTGRESQL_NEARBY.bindparams(
            words=list(spellings.words),
            lead=token[:LEADING_CHARS],
            patterns=[f"{gap.prefix}_{gap.suffix}" for gap in spellings.gaps],
        )
    return tuple(session.execute(statement).scalars())
