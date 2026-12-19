from __future__ import annotations

from dataclasses import dataclass

from .models import LumaMod, RenoDxMod


@dataclass(frozen=True, slots=True)
class CatalogEntry:
    kind: str
    name: str
    status: str
    creator: str
    source_url: str | None
    download_url: str | None
    notes: str = ""


def catalog_entries(renodx: list[RenoDxMod], luma: list[LumaMod]) -> list[CatalogEntry]:
    entries = [
        CatalogEntry(
            "RenoDX", mod.name, mod.status, mod.maintainer,
            mod.source_url, mod.url,
        )
        for mod in renodx
    ]
    entries.extend(
        CatalogEntry(
            "Luma", mod.name, mod.status, mod.author,
            mod.source_url, mod.url, mod.notes,
        )
        for mod in luma
    )
    return sorted(entries, key=lambda entry: (entry.kind.casefold(), entry.name.casefold()))


def filter_catalog(
    entries: list[CatalogEntry], query: str = "", kind: str = "All",
) -> list[CatalogEntry]:
    terms = query.casefold().split()
    wanted_kind = kind.casefold()
    result = []
    for entry in entries:
        if wanted_kind != "all" and entry.kind.casefold() != wanted_kind:
            continue
        haystack = " ".join((entry.kind, entry.name, entry.status, entry.creator, entry.notes)).casefold()
        if all(term in haystack for term in terms):
            result.append(entry)
    return result
