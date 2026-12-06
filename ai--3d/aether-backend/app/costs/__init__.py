"""P3-COST-001: what did this project cost Allure to produce?

`events.record_cost` writes one append-only row per expensive operation, in
the provider's own unit. `pricing` turns units into money ONLY through rates
that cite a source and a date. `report.project_cost` adds it all up from the
events alone.
"""
from .events import CATEGORIES, UNITS, record_cost  # noqa: F401
