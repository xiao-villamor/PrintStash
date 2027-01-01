"""Offline product references, separate from a workshop's physical rolls."""

import csv
from functools import cache
from importlib.resources import files
from threading import Lock
from unicodedata import combining, normalize

from app.schemas.spool_inventory import CatalogPage, CatalogProduct

_index_lock = Lock()


def _fold(value: str) -> str:
    if value.isascii():
        return value.lower()
    return "".join(c for c in normalize("NFKD", value.casefold()) if not combining(c))


@cache
def _references() -> tuple[tuple[str, CatalogProduct], ...]:
    indexed = []
    with (
        files(__package__)
        .joinpath("products.csv")
        .open("r", encoding="utf-8") as stream
    ):
        for record in csv.DictReader(stream):
            product = CatalogProduct.model_validate(
                {
                    **{key: value or None for key, value in record.items()},
                    "colors": record["colors"].split(),
                }
            )
            text = " ".join(
                (
                    product.vendor,
                    product.material,
                    product.name,
                    f"{product.initial_g:g}g",
                    f"{product.diameter_mm:g}mm",
                    *product.colors,
                    product.finish or "",
                    product.id,
                )
            )
            indexed.append((_fold(text), product))
    return tuple(indexed)


def search(query: str, offset: int, limit: int) -> CatalogPage:
    terms = _fold(query).split()
    with _index_lock:
        references = _references()
    matches = [
        product
        for text, product in references
        if all(term in text or term == product.spool_type for term in terms)
    ]
    return CatalogPage(total=len(matches), products=matches[offset : offset + limit])
