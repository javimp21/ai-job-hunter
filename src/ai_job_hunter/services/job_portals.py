"""Job portals fetched alongside company boards, at most once per polling interval.

Portals aggregate many employers, so they are queried with filters (country,
keywords) rather than crawled. Each portal's last successful fetch is kept in
a small local state file so frequent scheduled runs respect the portal's
terms (Himalayas: data refreshes daily).
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from ai_job_hunter.connectors.adzuna import DEFAULT_SEARCHES as ADZUNA_DEFAULT_SEARCHES, AdzunaConnector, AdzunaConnectorError
from ai_job_hunter.connectors.arbeitnow import ArbeitnowConnector, ArbeitnowConnectorError
from ai_job_hunter.connectors.fourdayweek import FourDayWeekConnector, FourDayWeekConnectorError
from ai_job_hunter.connectors.himalayas import DEFAULT_QUERIES as HIMALAYAS_DEFAULT_QUERIES, HimalayasConnector, HimalayasConnectorError
from ai_job_hunter.connectors.jobr import DATA_PORTAL, JobrConnector, JobrConnectorError, JobrDataConnector
from ai_job_hunter.connectors.jobtech import JobTechConnector, JobTechConnectorError
from ai_job_hunter.connectors.manfred import ManfredConnector, ManfredConnectorError
from ai_job_hunter.connectors.jobicy import JobicyConnector, JobicyConnectorError
from ai_job_hunter.connectors.pythonjobs import PythonJobsConnector, PythonJobsConnectorError
from ai_job_hunter.connectors.remote_backend_jobs import RemoteBackendJobsConnector, RemoteBackendJobsConnectorError
from ai_job_hunter.connectors.remoteok import RemoteOKConnector, RemoteOKConnectorError
from ai_job_hunter.connectors.remotive import RemotiveConnector, RemotiveConnectorError
from ai_job_hunter.connectors.fantastic_jobs import FantasticJobsConnector, FantasticJobsConnectorError
from ai_job_hunter.connectors.theirstack import TheirStackConnector, TheirStackConnectorError
from ai_job_hunter.connectors.weworkremotely import WeWorkRemotelyConnector, WeWorkRemotelyConnectorError
from ai_job_hunter.domain.normalized_job import NormalizedJob
from ai_job_hunter.sectors.engine import DATA_ENGINEERING_SECTOR, SectorTemplateError, get_template

DEFAULT_STATE_PATH = Path("data/local/portal-state.json")
LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class PortalSpec:
    name: str
    min_interval: timedelta
    build: Callable[[httpx.Client | None], object]
    errors: tuple[type[Exception], ...]
    build_for_sectors: Callable[[httpx.Client | None, Sequence[str]], object] | None = None


def _sector_portal_queries(sectors: Sequence[str]) -> tuple[str, ...]:
    queries: list[str] = []
    for sector in sectors:
        try:
            template = get_template(sector).template
        except SectorTemplateError:
            continue
        queries.extend(template.portal_queries)
    return tuple(dict.fromkeys(queries))


def _sector_remotive_categories(sectors: Sequence[str]) -> tuple[str, ...]:
    categories: list[str] = []
    for sector in sectors:
        try:
            template = get_template(sector).template
        except SectorTemplateError:
            continue
        categories.extend(template.remotive_categories)
    return tuple(dict.fromkeys(categories)) or ("software-dev",)


def _build_himalayas(client: httpx.Client | None, sectors: Sequence[str]) -> HimalayasConnector:
    queries = _sector_portal_queries(sectors) or HIMALAYAS_DEFAULT_QUERIES
    return HimalayasConnector(queries=queries, client=client)


def _build_adzuna(client: httpx.Client | None, sectors: Sequence[str]) -> AdzunaConnector:
    from ai_job_hunter.config import get_settings

    settings = get_settings()
    searches = list(ADZUNA_DEFAULT_SEARCHES)
    for sector in sectors:
        if sector == "software":
            continue
        try:
            extra = get_template(sector).template.portal_queries[:2]
        except SectorTemplateError:
            continue
        for query in extra:
            searches.extend((
                (query, "Madrid"),
                (f"{query} remoto", None),
                (query, None, "nl"),
                (query, None, "ch"),
            ))
    return AdzunaConnector(
        app_id=settings.adzuna_app_id,
        app_key=settings.adzuna_app_key,
        searches=tuple(dict.fromkeys(searches)),
        client=client,
    )


class _RemotiveSoftwareDev:
    """Remotive request(s) for the active sectors' categories (Remotive asks for few calls a day)."""

    def __init__(
        self,
        client: httpx.Client | None,
        categories: Sequence[str] = ("software-dev",),
        pause_seconds: float = 2.0,
    ) -> None:
        self._client = client
        self._categories = tuple(dict.fromkeys(categories)) or ("software-dev",)
        self._pause = pause_seconds

    def fetch_jobs(self) -> list[NormalizedJob]:
        jobs: dict[str, NormalizedJob] = {}
        for index, category in enumerate(self._categories):
            if index and self._pause:
                time.sleep(self._pause)
            with RemotiveConnector(category=category, client=self._client) as connector:
                for offer in connector.fetch_jobs():
                    jobs.setdefault(offer.external_id or offer.source_url or offer.title, offer)
        return list(jobs.values())


PORTALS: dict[str, PortalSpec] = {
    "himalayas": PortalSpec(
        name="himalayas",
        min_interval=timedelta(hours=20),
        build=lambda client: HimalayasConnector(client=client),
        errors=(HimalayasConnectorError,),
        build_for_sectors=_build_himalayas,
    ),
    "manfred": PortalSpec(
        name="manfred",
        min_interval=timedelta(hours=1),
        build=lambda client: ManfredConnector(client=client),
        errors=(ManfredConnectorError,),
    ),
    # Adzuna: free tier is ~250 calls/day and each run makes up to 28 (ES, NL, CH); needs ADZUNA_APP_ID/KEY.
    "adzuna": PortalSpec(
        name="adzuna",
        min_interval=timedelta(hours=12),
        build=lambda client: AdzunaConnector.from_settings(client),
        errors=(AdzunaConnectorError,),
        build_for_sectors=_build_adzuna,
    ),
    # Fantastic.jobs: recent LinkedIn/job-board postings with full text; one credit per job and per request (the trial
    # allows 50 requests a week), so it is polled every 4 hours; opt-in via JOB_PORTALS.
    "fantastic_jobs": PortalSpec(
        name="fantastic_jobs",
        min_interval=timedelta(hours=4),
        build=lambda client: FantasticJobsConnector.from_settings(client),
        errors=(FantasticJobsConnectorError,),
    ),
    # TheirStack: paid aggregator (one credit per job); opt-in via JOB_PORTALS, capped by THEIRSTACK_DAILY_CREDITS.
    "theirstack": PortalSpec(
        name="theirstack",
        min_interval=timedelta(hours=6),
        build=lambda client: TheirStackConnector.from_settings(client),
        errors=(TheirStackConnectorError,),
    ),
    "remoteok": PortalSpec(
        name="remoteok",
        min_interval=timedelta(hours=4),
        build=lambda client: RemoteOKConnector(client=client),
        errors=(RemoteOKConnectorError,),
    ),
    "remotive": PortalSpec(
        name="remotive",
        min_interval=timedelta(hours=6),
        build=lambda client: _RemotiveSoftwareDev(client),
        errors=(RemotiveConnectorError,),
        build_for_sectors=lambda client, sectors: _RemotiveSoftwareDev(
            client, categories=_sector_remotive_categories(sectors)
        ),
    ),
    "jobicy": PortalSpec(
        name="jobicy",
        min_interval=timedelta(hours=4),
        build=lambda client: JobicyConnector(client=client),
        errors=(JobicyConnectorError,),
    ),
    # Arbeitnow refreshes hourly; one request returns the newest ~300 jobs (mostly Germany/EU).
    "arbeitnow": PortalSpec(
        name="arbeitnow",
        min_interval=timedelta(hours=3),
        build=lambda client: ArbeitnowConnector(client=client),
        errors=(ArbeitnowConnectorError,),
    ),
    # 4dayweek.io: remote engineering jobs of the last 7 days, up to 3 pages of 100 (API limit: 60 req/min).
    "fourdayweek": PortalSpec(
        name="fourdayweek",
        min_interval=timedelta(hours=6),
        build=lambda client: FourDayWeekConnector(client=client),
        errors=(FourDayWeekConnectorError,),
    ),
    # We Work Remotely: three category RSS feeds (ttl 60 min), 2 s apart.
    "weworkremotely": PortalSpec(
        name="weworkremotely",
        min_interval=timedelta(hours=4),
        build=lambda client: WeWorkRemotelyConnector(client=client),
        errors=(WeWorkRemotelyConnectorError,),
    ),
    "pythonjobs": PortalSpec(
        name="pythonjobs",
        min_interval=timedelta(hours=12),
        build=lambda client: PythonJobsConnector(client=client),
        errors=(PythonJobsConnectorError,),
    ),
    "jobtech": PortalSpec(
        name="jobtech",
        min_interval=timedelta(hours=12),
        build=lambda client: JobTechConnector(client=client),
        errors=(JobTechConnectorError,),
    ),
    "jobr": PortalSpec(
        name="jobr",
        min_interval=timedelta(hours=6),
        build=lambda client: JobrConnector(client=client),
        errors=(JobrConnectorError,),
    ),
    DATA_PORTAL: PortalSpec(
        name=DATA_PORTAL,
        min_interval=timedelta(hours=6),
        build=lambda client: JobrDataConnector(client=client),
        errors=(JobrConnectorError,),
    ),
    "remote_backend_jobs": PortalSpec(
        name="remote_backend_jobs",
        min_interval=timedelta(hours=4),
        build=lambda client: RemoteBackendJobsConnector(client=client),
        errors=(RemoteBackendJobsConnectorError,),
    ),
}


@dataclass(frozen=True, slots=True)
class PortalFailure:
    portal: str
    error_type: str


def sector_excluded_providers(sector: str) -> tuple[str, ...]:
    """Data search results are shared with the data sector, not the other searches."""

    return () if sector == DATA_ENGINEERING_SECTOR else (DATA_PORTAL,)


def parse_portal_names(value: str | Sequence[str] | None) -> tuple[str, ...]:
    """Validate a comma-separated (or listed) portal selection."""

    if value is None:
        return ()
    items = value.split(",") if isinstance(value, str) else list(value)
    names = tuple(dict.fromkeys(item.strip().casefold() for item in items if item and item.strip()))
    unknown = [name for name in names if name not in PORTALS]
    if unknown:
        raise ValueError("Unknown job portal(s): " + ", ".join(unknown) + ". Known: " + ", ".join(PORTALS))
    return names


def due_portals(names: Sequence[str], *, state_path: Path = DEFAULT_STATE_PATH, now: datetime | None = None) -> list[str]:
    moment = now or datetime.now(UTC)
    state = _load_state(state_path)
    due = []
    for name in names:
        last = state.get(name)
        if last is None or moment - last >= PORTALS[name].min_interval:
            due.append(name)
    return due


def fetch_portals(
    names: Sequence[str],
    *,
    client: httpx.Client | None = None,
    state_path: Path = DEFAULT_STATE_PATH,
    record: bool = True,
    now: datetime | None = None,
    sectors: Sequence[str] = ("software",),
) -> tuple[list[NormalizedJob], list[PortalFailure]]:
    """Fetch the given portals; on success remember the time (unless ``record`` is False)."""

    moment = now or datetime.now(UTC)
    offers: list[NormalizedJob] = []
    failures: list[PortalFailure] = []
    state = _load_state(state_path)
    for name in names:
        spec = PORTALS[name]
        try:
            connector = (
                spec.build_for_sectors(client, sectors)
                if spec.build_for_sectors is not None
                else spec.build(client)
            )
            fetched = connector.fetch_jobs()  # type: ignore[attr-defined]
        except spec.errors as error:
            # Portal error messages are safe by construction (status/type only, no credentials).
            LOGGER.warning("Portal %s skipped: %s", name, error)
            failures.append(PortalFailure(name, type(error).__name__))
            continue
        offers.extend(fetched)
        state[name] = moment
    if record:
        _save_state(state_path, state)
    return offers, failures


def _load_state(path: Path) -> dict[str, datetime]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    state: dict[str, datetime] = {}
    if isinstance(raw, dict):
        for name, value in raw.items():
            try:
                parsed = datetime.fromisoformat(value)
            except (TypeError, ValueError):
                continue
            state[name] = parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return state


def _save_state(path: Path, state: dict[str, datetime]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps({name: value.isoformat() for name, value in state.items()}), encoding="utf-8")
    os.replace(temporary, path)
