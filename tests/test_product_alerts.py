"""Alert limits, the evaluator's assessment and the short weekly summary (offline)."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from ai_job_hunter.candidates.prefilter import VISA_OFFERED_REASON
from ai_job_hunter.candidates import CandidateConfig, JobFacts
from ai_job_hunter.candidates.role_focus import screen_offer
from ai_job_hunter.claude_engine import ClaudeJobDecisionEngine
from ai_job_hunter.config import Settings
from ai_job_hunter.decision_engine import (
    DecisionCache,
    FinalDecision,
    JobAssessment,
    JobDecisionContext,
    JobDecisionError,
    evaluate_job_decision,
)
from ai_job_hunter.models import Company, Job, OpportunityNotification
from ai_job_hunter.models.usage import UsageEvent
from ai_job_hunter.services import opportunities
from ai_job_hunter.services.ingestion import ingest_job
from ai_job_hunter.services.notifications import (
    TELEGRAM_CHANNEL,
    format_notification_message,
    preview_notifications,
    send_notifications,
)
from ai_job_hunter.services.opportunities import EvaluationOutcome, reevaluate_jobs
from ai_job_hunter.services.weekly_report import build_weekly_report, format_weekly_message
from tests import test_weekly_report as weekly_tests
from tests.test_claude_engine import _tool_answer
from tests.test_notifications import FakeProvider, _install_opportunities, _opportunity, _seed_evaluation
from tests.test_product_engineering_focus import PRODUCT_TEXT, SECTOR, candidate, offer

ASSESSMENT = {
    "company_type": "product",
    "place_eligibility": "yes",
    "fit_reason": "Buscan a alguien que ponga agentes en producción, como tu RAG.",
    "red_flags": ["piden 2 años de experiencia"],
}


# --- alert limits


def _person(**tuning: object) -> CandidateConfig:
    return CandidateConfig.model_validate({"profile": {}, "tuning": tuning})


def _seed_feed(session, monkeypatch, *priorities: int, decision=FinalDecision.REVIEW, company=None):
    """One offer per priority, each from its own company unless ``company`` is given."""

    items = []
    for index, priority in enumerate(priorities):
        job, evaluation = _seed_evaluation(session, decision.value, fingerprint=f"fp-{uuid4()}")
        name = company or f"Company {priority}-{index}"
        session.get(Company, job.company_id).name = name
        items.append(
            _opportunity(
                job.id, decision, priority, fingerprint=evaluation.evaluation_fingerprint, company=name,
                title=f"Role number {priority} {'abcdefgh'[index]}",
            )
        )
    session.commit()
    _install_opportunities(monkeypatch, items)
    return items


def test_the_daily_limit_sends_the_best_first_and_keeps_the_rest_waiting(db_session, monkeypatch):
    items = _seed_feed(db_session, monkeypatch, 90, 88, 86, 84)
    provider = FakeProvider()
    person = _person(max_alerts_per_day=3)

    first = send_notifications(db_session, person, provider)
    again = send_notifications(db_session, person, provider)

    assert (first.sent, again.sent, len(provider.messages)) == (3, 0, 3)
    waiting = db_session.scalars(select(OpportunityNotification).where(OpportunityNotification.status == "PENDING")).all()
    assert [row.job_id for row in waiting] == [items[3].job_id]

    for row in db_session.scalars(select(OpportunityNotification).where(OpportunityNotification.status == "SENT")):
        row.sent_at = datetime.now(UTC) - timedelta(hours=25)
    db_session.commit()
    assert send_notifications(db_session, person, provider).sent == 1


def test_what_a_run_limit_leaves_out_goes_out_in_the_next_run(db_session, monkeypatch):
    _seed_feed(db_session, monkeypatch, 90, 88, 86)
    provider = FakeProvider()

    assert send_notifications(db_session, _person(), provider, limit=2).sent == 2
    assert send_notifications(db_session, _person(), provider, limit=2).sent == 1


def test_a_company_waits_after_an_alert_unless_the_new_offer_is_an_apply(db_session, monkeypatch):
    provider = FakeProvider()
    person = _person(company_cooldown_days=7)
    _seed_feed(db_session, monkeypatch, 90, 88, company="Acme")
    assert send_notifications(db_session, person, provider).sent == 1  # one per company, also inside a run

    _seed_feed(db_session, monkeypatch, 95, company="Acme")
    assert send_notifications(db_session, person, provider).sent == 0
    assert "company_cooldown" in set(db_session.scalars(select(OpportunityNotification.suppression_reason)))

    _seed_feed(db_session, monkeypatch, 80, company="Acme", decision=FinalDecision.APPLY)
    assert send_notifications(db_session, person, provider).sent == 1


@pytest.mark.parametrize(("bar", "alerts"), [(None, 1), (60, 1), (75, 0)])
def test_an_apply_can_have_its_own_bar(db_session, monkeypatch, bar, alerts):
    _seed_feed(db_session, monkeypatch, 70, decision=FinalDecision.APPLY)
    assert len(preview_notifications(db_session, _person(notify_apply_min_priority=bar))) == alerts


# --- the assessment in the alert


def _assessed(item, **changes):
    return dataclasses.replace(item, jev_reasons={**item.jev_reasons, "assessment": {**ASSESSMENT, **changes}})


def test_the_message_says_why_it_fits_and_the_red_flags():
    message = format_notification_message(_assessed(_opportunity(uuid4(), FinalDecision.REVIEW, 85)))
    assert "💡 Buscan a alguien que ponga agentes en producción, como tu RAG." in message
    assert "🚩 piden 2 años de experiencia" in message


def test_free_text_cannot_plant_links_or_markup():
    item = _assessed(
        _opportunity(uuid4(), FinalDecision.REVIEW, 85),
        fit_reason='<b>Entra</b> en https://evil.test/x o evil.test/login o escribe a a@evil.test ' + "x" * 900,
        red_flags=["www.evil.test", 7, None],
    )
    message = format_notification_message(item)
    assert "evil.test" not in message and "<b>Entra" not in message
    assert max(len(line) for line in message.splitlines()) < 400


@pytest.mark.parametrize(("place", "alerts"), [("yes", 1), ("unclear", 0), ("no", 0)])
def test_an_unconfirmed_place_alerts_only_when_the_posting_seems_to_allow_it(db_session, monkeypatch, place, alerts):
    item = _seed_feed(db_session, monkeypatch, 90)[0]
    unknown = dataclasses.replace(
        _assessed(item, place_eligibility=place), location=None, remote_policy=None,
        deterministic_result={"signals": {"geography": {"status": "UNKNOWN"}}},
    )
    _install_opportunities(monkeypatch, [unknown])

    previews = preview_notifications(db_session, _person())

    assert len(previews) == alerts
    assert all("parece admitir España o Europa: confírmalo" in preview.message for preview in previews)


@pytest.mark.parametrize(
    ("place", "said", "unsaid"),
    [
        ("yes", "parece admitir España o Europa", "no confirma si puedes"),
        ("unclear", "no confirma si puedes trabajar desde España", "parece admitir"),
        (None, "no confirma si puedes trabajar desde España", "parece admitir"),
    ],
)
def test_the_message_about_an_unknown_place_follows_what_the_evaluator_read(place, said, unsaid):
    item = _opportunity(uuid4(), FinalDecision.REVIEW, 85)
    if place:
        item = _assessed(item, place_eligibility=place)
    unknown = {"signals": {"geography": {"status": "UNKNOWN"}}}
    message = format_notification_message(
        dataclasses.replace(item, location="Remote job", remote_policy="REMOTE", deterministic_result=unknown)
    )
    assert said in message and unsaid not in message


@pytest.mark.parametrize(("place", "alerts"), [("yes", 1), ("unclear", 1), ("no", 0)])
def test_an_offer_that_sponsors_the_visa_alerts_and_says_so(db_session, monkeypatch, place, alerts):
    item = _seed_feed(db_session, monkeypatch, 90)[0]
    geography = {"status": "UNKNOWN", "reason": VISA_OFFERED_REASON}
    sponsored = dataclasses.replace(
        _assessed(item, place_eligibility=place), location="San Francisco", remote_policy=None,
        deterministic_result={"signals": {"geography": geography}},
    )
    _install_opportunities(monkeypatch, [sponsored])

    previews = preview_notifications(db_session, _person())

    assert len(previews) == alerts
    for preview in previews:
        assert "Necesitas visado para trabajar ahí" in preview.message
        assert "parece admitir" not in preview.message and "no indica modalidad" not in preview.message


def test_a_known_place_needs_no_note_about_it():
    item = _assessed(_opportunity(uuid4(), FinalDecision.REVIEW, 85), place_eligibility="yes")
    known = {"signals": {"geography": {"status": "COMPATIBLE"}}}
    message = format_notification_message(dataclasses.replace(item, deterministic_result=known))
    assert "parece admitir" not in message and "no confirma si puedes" not in message


def test_portal_snippets_alert_only_in_a_sector_with_a_focus_and_say_so(db_session, monkeypatch):
    item = _seed_feed(db_session, monkeypatch, 90)[0]
    _install_opportunities(monkeypatch, [dataclasses.replace(item, url="https://www.adzuna.es/details/1")])

    assert preview_notifications(db_session, _person()) == []
    previews = preview_notifications(db_session, candidate())
    assert len(previews) == 1 and "solo da un resumen" in previews[0].message


# --- the engine


class FakeClaude:
    def __init__(self, answer=None, stop_reason="tool_use"):
        self.requests: list[dict] = []
        self.messages = SimpleNamespace(create=self._create)
        self._answer, self._stop = answer, stop_reason

    def _create(self, **request):
        self.requests.append(request)
        content = [SimpleNamespace(type="tool_use", input=self._answer)] if self._answer else []
        usage = SimpleNamespace(input_tokens=3200, output_tokens=200)
        return SimpleNamespace(content=content, model="claude-haiku-5-5", usage=usage, stop_reason=self._stop)


def _context(config=None, **changes) -> JobDecisionContext:
    config = config or candidate()
    item = offer(**changes)
    facts = JobFacts.from_normalized_job(item, sector=SECTOR)
    return JobDecisionContext(offer=item, candidate=config, facts=facts, deterministic=screen_offer(item, facts, config))


def _decide(assessment: object, **changes):
    engine = ClaudeJobDecisionEngine(client=FakeClaude(_tool_answer(assessment=assessment)))
    return evaluate_job_decision(_context(**changes), engine, policy_version=opportunities.POLICY_VERSION_V2)


def test_only_a_sector_with_a_focus_is_asked_for_the_assessment():
    engine = ClaudeJobDecisionEngine(client=FakeClaude())
    spec = opportunities.rubric_spec_for_sector(SECTOR)
    asked = engine.build_request(_context(), spec)
    plain = engine.build_request(_context(candidate(sector="software")), opportunities.rubric_spec_for_sector("software"))

    assert "assessment" in asked["tools"][0]["input_schema"]["required"] and "fit_reason" in asked["system"]
    assert "assessment" not in plain["tools"][0]["input_schema"]["properties"] and "fit_reason" not in plain["system"]


def test_models_that_reject_a_forced_tool_are_not_sent_one():
    spec = opportunities.rubric_spec_for_sector(SECTOR)
    assert ClaudeJobDecisionEngine().build_request(_context(), spec)["tool_choice"]["type"] == "tool"
    assert ClaudeJobDecisionEngine(model="claude-sonnet-5-6").build_request(_context(), spec)["tool_choice"] == {"type": "auto"}


def test_a_product_company_can_be_an_apply_and_keeps_its_assessment():
    result = _decide(ASSESSMENT, description=PRODUCT_TEXT * 2)
    assert result.final_decision is FinalDecision.APPLY
    assert result.assessment.fit_reason == ASSESSMENT["fit_reason"]


@pytest.mark.parametrize("kind", ["consultancy", "STAFFING"])
def test_work_for_other_companies_is_skipped_even_with_perfect_answers(kind):
    assert _decide({**ASSESSMENT, "company_type": kind}).final_decision is FinalDecision.SKIP


def test_a_place_the_person_cannot_work_from_is_never_an_apply():
    excluded = {**ASSESSMENT, "place_eligibility": "no"}
    assert _decide(excluded).final_decision is FinalDecision.REVIEW  # the stated location said otherwise: a person looks
    assert _decide(excluded, location=None, remote_policy=None).final_decision is FinalDecision.SKIP


@pytest.mark.parametrize("raw", [None, "text", {"company_type": "startup", "red_flags": "none", "fit_reason": 3}])
def test_an_odd_assessment_becomes_unknown_and_never_loses_the_answers(raw):
    result = _decide(raw)
    assert result.jev_answers is not None
    assert result.assessment is None or result.assessment == JobAssessment()


@pytest.mark.parametrize("stop", ["refusal", "max_tokens"])
def test_an_unfinished_answer_is_an_error_not_a_decision(stop):
    with pytest.raises(JobDecisionError, match=stop):
        ClaudeJobDecisionEngine(client=FakeClaude(_tool_answer(), stop_reason=stop)).evaluate(_context())


def test_the_cache_keeps_the_assessment(tmp_path):
    client = FakeClaude(_tool_answer(assessment={**ASSESSMENT, "company_type": "consultancy"}))
    engine, cache = ClaudeJobDecisionEngine(client=client), DecisionCache(tmp_path / "cache.local.json")
    results = [
        evaluate_job_decision(_context(), engine, cache=cache, policy_version=opportunities.POLICY_VERSION_V2)
        for _ in range(2)
    ]
    assert len(client.requests) == 1 and results[1].cache_hit
    assert [item.final_decision for item in results] == [FinalDecision.SKIP] * 2


def test_projects_reach_the_evaluator_and_leave_old_fingerprints_alone():
    config = candidate()
    with_projects = config.model_copy(
        update={"profile": config.profile.model_copy(update={"projects": ["RAG assistant in production"]})}
    )
    state = ClaudeJobDecisionEngine().build_request(_context(with_projects), opportunities.rubric_spec_for_sector(SECTOR))
    assert "RAG assistant in production" in state["messages"][0]["content"]
    assert opportunities._config_fingerprint(config, "e") != opportunities._config_fingerprint(with_projects, "e")


def test_the_settings_choose_the_engine(monkeypatch):
    monkeypatch.setattr(opportunities, "get_settings", lambda: Settings(_env_file=None, decision_engine="claude"))
    engine = opportunities._default_engine()
    assert engine.cache_identity == "claude/claude-haiku-5-5" and engine.daily_attempt_limit == 40
    assert Settings.model_fields["decision_engine"].default == "jev"


# --- the daily limit of evaluations


def _jobs(session, count: int):
    ids = [
        ingest_job(session, offer(external_id=f"role-{n}", source_url=f"https://jobs.example.test/{n}", company_name=f"Acme {n}")).job_id
        for n in range(count)
    ]
    session.commit()
    return ids


def test_every_attempt_counts_against_the_daily_limit(db_session, tmp_path):
    ids = _jobs(db_session, 3)
    client = FakeClaude(_tool_answer(assessment=ASSESSMENT))
    engine = ClaudeJobDecisionEngine(client=client, daily_attempt_limit=2)
    cache = DecisionCache(tmp_path / "cache.local.json")

    first = reevaluate_jobs(db_session, candidate(), ids, max_jev_jobs=10, cache=cache, engine=engine)
    second = reevaluate_jobs(db_session, candidate(), ids, max_jev_jobs=10, cache=cache, engine=engine)

    assert (first.jev_evaluated, first.pending_budget, len(client.requests)) == (2, 1, 2)
    assert (second.jev_evaluated, second.pending_budget) == (0, 1)
    assert db_session.scalar(select(func.count()).select_from(UsageEvent)) == 2


def test_an_offer_that_keeps_failing_stops_being_tried_for_the_day(db_session, tmp_path):
    ids = _jobs(db_session, 1)
    client = FakeClaude(stop_reason="refusal")
    engine = ClaudeJobDecisionEngine(client=client, daily_attempt_limit=40)

    outcomes = [
        reevaluate_jobs(
            db_session, candidate(), ids, max_jev_jobs=10, engine=engine, cache=DecisionCache(tmp_path / "c.local.json")
        ).items[0].outcome
        for _ in range(5)
    ]

    assert outcomes == [EvaluationOutcome.PENDING_ERROR] * 3 + [EvaluationOutcome.PENDING_BUDGET] * 2
    assert len(client.requests) == 3


def test_a_large_traditional_company_loses_points_whoever_noticed_it():
    def labels(company: str, assessment: dict | None) -> list[str]:
        prepared = opportunities._prepare_offer(offer(company_name=company), candidate(), engine_identity="test")
        return [label for _points, label in opportunities._priority_adjustments(prepared.context, assessment)]

    assert labels("Acme", ASSESSMENT) == []
    assert labels("Acme", {**ASSESSMENT, "company_type": "corporate"}) == ["gran empresa tradicional (−15)"]
    assert labels("Amazon", None) == ["gran empresa tradicional (−15)"]


# --- the weekly summary


def test_the_weekly_summary_of_a_focused_sector_is_short_and_lists_what_was_not_alerted(db_session, monkeypatch):
    jobs = [weekly_tests._seed_job(db_session, age_days=2, company=f"Company {n}") for n in range(3)]
    items = [
        weekly_tests._item(jobs[0], FinalDecision.REVIEW, title="Product Engineer", priority=74),
        weekly_tests._item(jobs[1], FinalDecision.REVIEW, title="AI Engineer", priority=72),
        weekly_tests._item(jobs[2], FinalDecision.REVIEW, title="Backend Engineer", priority=30),
    ]
    weekly_tests._install(monkeypatch, items)
    weekly_tests._ledger(db_session, jobs[1], TELEGRAM_CHANNEL, sent_at=weekly_tests.NOW - timedelta(days=1))

    message = format_weekly_message(build_weekly_report(db_session, candidate(), now=weekly_tests.NOW))

    assert "Product Engineer" in message and "AI Engineer" not in message and "Backend Engineer" not in message
    assert "Sugerencias" not in message and len(message) < 1200
    assert db_session.scalar(select(func.count()).select_from(Job)) == 3
