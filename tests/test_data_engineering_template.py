from __future__ import annotations

import dataclasses
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from ai_job_hunter.candidates import CandidateConfig, JobFacts, PreFilterDecision, evaluate_job
from ai_job_hunter.candidates.prefilter import SignalStatus, title_may_be_relevant_for_any
from ai_job_hunter.candidates.technologies import extract_job_technologies
from ai_job_hunter.company_leads import load_company_leads
from ai_job_hunter.connectors.factory import build_job_connectors
from ai_job_hunter.decision_engine import DecisionCache, FinalDecision, build_decision_contexts
from ai_job_hunter.domain.normalized_job import NormalizedJob, RemoteEligibility, RemotePolicy
from ai_job_hunter.jev import build_jev_questions
from ai_job_hunter.job_sources import JobSourcesConfig
from ai_job_hunter.rubric import RUBRIC_SPEC, rubric_spec_for_sector, rubric_version_for_sector
from ai_job_hunter.sectors.engine import classify_role_family, get_template, list_sector_ids
from ai_job_hunter.services import job_portals, opportunities
from ai_job_hunter.services.notifications import format_notification_message
from ai_job_hunter.services.onboarding import available_sectors, build_config
from tests.test_candidate_prefilter import make_config, make_offer
from tests.test_notifications import _opportunity

TARGET_TITLES = [
    "Data Engineer",
    "Junior Data Engineer",
    "Senior Data Engineer (Python / Spark)",
    "Ingeniero de Datos",
    "Ingeniera de Datos Junior",
    "Desarrollador de Datos",
    "Big Data Engineer",
    "Cloud Data Engineer",
    "Databricks Engineer",
    "Snowflake Engineer",
    "Spark Engineer",
    "Ingénieur Data (H/F)",
    "Data Engineer - Marketing",
    "Data Engineer - Finance",
    "Analytics Engineer",
    "Analytics Engineer II, Full Stack (Revenue Analytics)",
    "dbt Engineer",
    "ETL Developer",
    "Data Warehouse Engineer",
    "Data Platform Engineer",
    "Data Infrastructure Engineer",
    "Data Pipeline Engineer",
    "Streaming Data Engineer",
    "DataOps Engineer",
    "Dateningenieur (m/w/d)",
    "Data Architect",
    "Arquitecto de Datos",
]

NON_TARGET_TITLES = [
    "Backend Engineer",
    "Java Developer",
    "Frontend Engineer",
    "Full Stack Developer",
    "DevOps Engineer",
    "Site Reliability Engineer",
    "Data Entry Clerk",
    "Grabación de datos",
    "Data Privacy Officer",
    "Data Protection Officer (DPO)",
    "Data Privacy Engineer",
    "Data Labeling Specialist",
    "AI Data Rater",
    "Data Steward",
    "Data Scientist",
    "Data Analyst",
    "BI Developer",
    "Machine Learning Engineer",
    "Account Executive",
    "Sales Engineer",
    "Recruiter – Data Engineering",
    "Engineering Talent Pool",
]


@pytest.mark.parametrize("title", TARGET_TITLES)
def test_data_engineering_target_titles(title: str) -> None:
    result = classify_role_family(title, "data_engineering")
    assert result.fit == "TARGET", title


@pytest.mark.parametrize("title", NON_TARGET_TITLES)
def test_non_data_engineering_titles_are_rejected(title: str) -> None:
    assert classify_role_family(title, "data_engineering").fit == "NON_TARGET", title


def test_data_engineering_rubric_cache_and_onboarding_wiring() -> None:
    assert "data_engineering" in list_sector_ids()
    assert available_sectors()["data_engineering"] == "Ingeniería de datos"
    template = get_template("data_engineering").template
    assert template.core_signal_label == "ingeniería de datos"
    assert "Data Engineer" in template.role_examples
    assert "data engineer" in template.portal_queries
    assert "data" in template.remotive_categories
    assert template.alert_min_priority == 65

    class Question:
        def __init__(self, **fields):
            self.__dict__.update(fields)

    sdk = SimpleNamespace(Noul=Question, Score=Question)
    questions = build_jev_questions(sdk, "data_engineering")
    assert set(questions) == set(RUBRIC_SPEC["questions"])
    assert "data engineering" in questions["role_relevance"].instructions.lower()
    assert rubric_version_for_sector("data_engineering") == "job_decision_data_engineering_v1"
    assert rubric_spec_for_sector("data_engineering")["version"] != rubric_spec_for_sector("software")["version"]

    offer = make_offer(title="Data Engineer", description="Build Airflow, dbt and Snowflake pipelines in Python and SQL.")
    cache = DecisionCache("unused.json")
    keys = {
        cache.key_for(build_decision_contexts([offer], make_config(preferences={"sector": sector}))[0], "engine")
        for sector in ("software", "data_engineering")
    }
    assert len(keys) == 2

    profile = build_config({
        "current_role": "Data Engineer",
        "years_of_experience": 3,
        "primary_skills": ["Python", "SQL", "dbt"],
        "technologies": ["Snowflake", "Airflow", "Spark"],
        "languages": ["Spanish", "English"],
        "sector": "data_engineering",
        "role": "Data Engineer",
        "locations": ["Madrid", "Netherlands"],
        "relocation": True,
        "remote_preference": "ANY",
    })
    assert profile.preferences.sector == "data_engineering"
    assert profile.preferences.maximum_seniority.value == "SENIOR"


def test_data_engineering_technology_extraction_transferability_and_stack_scoring() -> None:
    description = (
        "Required: Python, SQL, PySpark, Apache Airflow, dbt, Snowflake and Terraform. "
        "Nice to have: Databricks, BigQuery, ClickHouse, Delta Lake, Apache Iceberg, Power BI, Microsoft Fabric."
    )
    found, required = extract_job_technologies("Data Engineer", description, sector="data_engineering")
    expected = {
        "airflow", "bigquery", "clickhouse", "databricks", "dbt", "delta lake", "iceberg",
        "microsoft fabric", "power bi", "python", "snowflake", "spark", "sql", "terraform",
    }
    assert expected <= set(found)
    assert {"airflow", "dbt", "python", "snowflake", "spark", "sql", "terraform"} <= set(required)
    # "Container Fabric" must not false-match Microsoft Fabric.
    assert "microsoft fabric" not in extract_job_technologies(
        "Software Engineer - Container Fabric", "Kubernetes", sector="data_engineering"
    )[0]

    candidate = make_config(
        profile={"primary_skills": ["Python", "SQL", "Snowflake", "Airflow"], "technologies": ["dbt"]},
        preferences={"sector": "data_engineering", "remote_preference": "ANY"},
    )
    bigquery_offer = make_offer(
        title="Data Engineer",
        description="Must have BigQuery and Dagster experience.",
        remote_policy=RemotePolicy.REMOTE,
        remote_eligibility=RemoteEligibility.SPAIN_ONLY,
    )
    result = evaluate_job(JobFacts.from_normalized_job(bigquery_offer, sector="data_engineering"), candidate)
    assert result.decision is not PreFilterDecision.REJECT
    assert set(result.signals.technology.transferable_technologies) >= {"bigquery", "dagster"}
    assert result.signals.technology.critical_mismatches == ()

    prepared = opportunities._prepare_offer(bigquery_offer, candidate, engine_identity="offline")
    assert sum(points for points, _label in opportunities._stack_adjustment(prepared.context)) == 5

    # A candidate whose own software profile includes TypeScript/React must not be penalized for them.
    ts_candidate = make_config(
        profile={"primary_skills": ["TypeScript", "React", "Node.js"], "technologies": ["TypeScript", "React"]},
        preferences={"sector": "software", "remote_preference": "ANY"},
    )
    ts_offer = make_offer(title="Full Stack Engineer", description="Required: TypeScript, React and Node.js.")
    ts_prepared = opportunities._prepare_offer(ts_offer, ts_candidate, engine_identity="offline")
    assert sum(points for points, _label in opportunities._stack_adjustment(ts_prepared.context)) == 0


def test_remote_in_acceptable_country_passes_when_relocation_is_allowed() -> None:
    offer = NormalizedJob(
        provider="greenhouse",
        external_id="nl-remote",
        title="Data Engineer",
        company_name="DutchCo",
        location="Remote - Netherlands",
        remote_policy=RemotePolicy.REMOTE,
        remote_eligibility=RemoteEligibility.COUNTRY_RESTRICTED,
        description="Build data pipelines with Python and SQL.",
    )
    willing = CandidateConfig.model_validate({
        "profile": {"current_country": "Spain", "years_of_experience": 2},
        "preferences": {
            "sector": "data_engineering",
            "acceptable_locations": ["Madrid", "Netherlands"],
            "relocation_willingness": True,
        },
    })
    not_willing = willing.model_copy(
        update={"preferences": willing.preferences.model_copy(update={"relocation_willingness": False})}
    )
    us_offer = offer.model_copy(update={"location": "Remote - United States"})

    assert evaluate_job(
        JobFacts.from_normalized_job(offer, sector="data_engineering"), willing
    ).signals.geography.status is SignalStatus.COMPATIBLE
    assert evaluate_job(
        JobFacts.from_normalized_job(offer, sector="data_engineering"), not_willing
    ).signals.geography.status is SignalStatus.INCOMPATIBLE
    assert evaluate_job(
        JobFacts.from_normalized_job(us_offer, sector="data_engineering"), willing
    ).signals.geography.status is SignalStatus.INCOMPATIBLE


def test_multi_sector_detail_filter_portals_and_sector_alert_labels(tmp_path, monkeypatch) -> None:
    config = JobSourcesConfig.model_validate(
        {"sources": [{"provider": "workday", "identifier": "acme/Acme", "company_name": "Acme", "region": "wd3"}]}
    )
    combined = build_job_connectors(config, sectors=("software", "data_engineering", "finance"))[0].detail_filter
    assert combined("Backend Engineer")
    assert combined("Data Engineer")
    assert combined("Accountant")
    assert not combined("Account Executive")
    assert title_may_be_relevant_for_any("Data Platform Architect", ("software", "data_engineering"))

    # Portals use the union of active sectors' queries and Remotive categories.
    seen_queries: list[str] = []
    seen_categories: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "himalayas.app":
            seen_queries.append(request.url.params["q"])
            return httpx.Response(200, json={"jobs": [], "nextCursor": None})
        if request.url.host == "remotive.com":
            seen_categories.append(request.url.params["category"])
            return httpx.Response(200, json={"jobs": []})
        return httpx.Response(404)

    monkeypatch.setattr("ai_job_hunter.services.job_portals.time.sleep", lambda _s: None)
    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        job_portals.fetch_portals(
            ["himalayas", "remotive"],
            client=client,
            state_path=tmp_path / "portals.json",
            record=False,
            sectors=("software", "data_engineering"),
        )
    finally:
        client.close()

    assert "backend engineer" in seen_queries and "data engineer" in seen_queries and "analytics engineer" in seen_queries
    assert seen_categories == ["software-dev", "data"]

    # Alerts use the sector's core signal label instead of hardcoding "backend".
    de_candidate = CandidateConfig.model_validate({"profile": {"current_country": "Spain"}, "preferences": {"sector": "data_engineering"}})
    item = dataclasses.replace(
        _opportunity(uuid4(), FinalDecision.REVIEW, 78, title="Data Engineer"),
        jev_signals={"role_relevance": {"value": 0.9}, "backend_relevance": {"value": 0.85}},
    )
    message = format_notification_message(item, candidate=de_candidate)
    assert "ingeniería de datos" in message
    assert "backend" not in message.lower()


def test_trading_fintech_data_leads_file_validates() -> None:
    leads_path = Path(__file__).parents[1] / "config" / "leads" / "trading-fintech-data-2026-11.json"
    loaded = load_company_leads(leads_path)
    assert len(loaded.leads) >= 25
    assert all(lead.website_url and lead.website_url.startswith("https://") for lead in loaded.leads)
    assert all(lead.careers_url is None for lead in loaded.leads)
