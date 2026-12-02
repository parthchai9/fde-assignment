"""The six mock systems as a standalone server, for the load test (ADR-0006, ADR-0009).

Run in its own processes, so the mocks' CPU is not charged to the app being measured. Serves each
system under /<name>, the same layout as the app's own /mock mount, so the app only needs
SERVICING_BACKEND_BASE_URL pointed here. Every worker holds identical seeded data and no fault is
injected, which is safe because the load test runs read-only journeys only.

Usage: uvicorn --factory mock_server:app --app-dir bench --workers N
"""

from __future__ import annotations

from starlette.applications import Starlette
from starlette.routing import Mount

from servicing import assembly
from servicing.mocks.faults import FaultInjector
from servicing.packs.loader import load_default_packs
from servicing.settings import Settings


def app() -> Starlette:
    settings = Settings(_env_file=None)
    faults = FaultInjector(latency_scale=settings.mock_latency_scale, seed=settings.fault_seed)
    apps = assembly.mock_apps(faults, load_default_packs(settings.packs_dir))
    return Starlette(routes=[Mount(f"/{name}", mock) for name, mock in apps.items()])
