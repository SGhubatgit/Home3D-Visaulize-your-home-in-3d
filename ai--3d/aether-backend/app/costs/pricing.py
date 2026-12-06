"""Rates that turn cost quantities into money (P3-COST-001).

"Any pricing figure used in planning cites a source and a date." So a rate
is refused unless it names both, and nothing here has a default price. A
quantity with no cited rate is reported in its own unit, as unpriced - the
honest answer to "what did it cost?" when nobody has looked the price up.

Rates live in `pricing/rates.json` next to `sourcing/`, as a list of:

    {"category": "meshy", "provider": "meshy", "model": "", "unit": "credits",
     "usd_per_unit": 0.0, "source_url": "https://...", "retrieved_on": "YYYY-MM-DD",
     "note": "which plan / tier this is"}

`model` empty matches every model of that provider.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Optional

RATES_FILE = Path(__file__).resolve().parent.parent.parent / "pricing" / "rates.json"


class PricingError(ValueError):
    """A rate without a source, a date or a valid number."""


@dataclass(frozen=True)
class Rate:
    category: str
    provider: str
    model: str
    unit: str
    usd_per_unit: float
    source_url: str
    retrieved_on: str
    note: str = ""

    def matches(self, category: str, provider: str, model: str, unit: str) -> bool:
        return (self.category == category and self.provider == provider and self.unit == unit
                and (not self.model or self.model == model))


def parse_rate(raw: dict) -> Rate:
    src = str(raw.get("source_url") or "").strip()
    when = str(raw.get("retrieved_on") or "").strip()
    if not src.startswith(("http://", "https://")):
        raise PricingError(f"a rate must cite its source URL: {raw!r}")
    try:
        date.fromisoformat(when)
    except ValueError as exc:
        raise PricingError(f"a rate must say when it was retrieved (YYYY-MM-DD): {raw!r}") from exc
    try:
        usd = float(raw["usd_per_unit"])
    except (KeyError, TypeError, ValueError) as exc:
        raise PricingError(f"a rate needs a numeric usd_per_unit: {raw!r}") from exc
    if usd < 0:
        raise PricingError(f"a price is never negative: {raw!r}")
    return Rate(category=str(raw.get("category", "")), provider=str(raw.get("provider", "")),
                model=str(raw.get("model", "")), unit=str(raw.get("unit", "")), usd_per_unit=usd,
                source_url=src, retrieved_on=when, note=str(raw.get("note", "")))


def load_rates(path: Optional[Path] = None) -> list[Rate]:
    p = path or RATES_FILE
    if not p.exists():
        return []
    data = json.loads(p.read_text("utf-8"))
    return [parse_rate(r) for r in (data.get("rates") if isinstance(data, dict) else data) or []]


def rate_for(rates: list[Rate], category: str, provider: str, model: str, unit: str) -> Optional[Rate]:
    """The most specific cited rate: an exact model beats a provider-wide one."""
    found = [r for r in rates if r.matches(category, provider, model, unit)]
    return max(found, key=lambda r: bool(r.model)) if found else None
