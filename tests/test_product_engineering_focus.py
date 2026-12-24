"""The product_engineering sector: title rules, role focus, relocation and priority weights (offline)."""

from __future__ import annotations

import pytest

from ai_job_hunter.candidates import CandidateConfig, JobFacts, PreFilterDecision
from ai_job_hunter.candidates.prefilter import SignalStatus
from ai_job_hunter.candidates.role_focus import company_in, needs_relocation, screen_offer
from ai_job_hunter.decision_engine import DecisionCache
from ai_job_hunter.sectors.engine import SectorTemplate, classify_role_family, get_template
from ai_job_hunter.services import opportunities
from tests.test_candidate_prefilter import make_offer

SECTOR = "product_engineering"
PRODUCT_TEXT = (
    "We are a small team at an early-stage startup building a scheduling product used every day by clinics. "
    "You will own features end-to-end, talk to customers every week and ship with TypeScript, React and Python. "
    "Our product uses LLM agents to answer phone calls, and you will help us measure and improve them in production. "
) * 3
PLAIN_TEXT = (
    "You will maintain backend services written in Java for the billing department, attend the planning meetings, "
    "write unit tests and documentation, and follow the coding standards defined by the architecture office. "
) * 4


def candidate(**preferences: object) -> CandidateConfig:
    values: dict[str, object] = {
        "sector": SECTOR,
        "minimum_salary": 30000,
        "target_salary": 38000,
        "salary_currency": "EUR",
        "salary_period": "YEAR",
        "preferred_locations": ["Madrid"],
        "acceptable_locations": ["Madrid", "European Union", "Switzerland"],
        "relocation_willingness": True,
        "acceptable_employment_types": ["FULL_TIME"],
        "maximum_seniority": "MID",
        "experience_floor_shortfall_tolerance": 3,
        "experience_range_shortfall_tolerance": 3,
    }
    values.update(preferences)
    return CandidateConfig.model_validate(
        {
            "profile": {
                "years_of_experience": 1,
                "current_country": "Spain",
                "languages": ["Spanish (native)", "English"],
                "eligible_countries": ["Spain", "Germany", "Ireland", "France"],
            },
            "preferences": values,
        }
    )


def offer(**changes: object):
    values: dict[str, object] = {
        "title": "Product Engineer",
        "company_name": "Acme",
        "description": PRODUCT_TEXT,
        "location": "Madrid",
        "remote_policy": "HYBRID",
        "remote_eligibility": "UNKNOWN",
        "salary_min": None,
        "salary_max": None,
        "currency": None,
        "salary_period": None,
    }
    values.update(changes)
    return make_offer(**values)


def screen(config: CandidateConfig | None = None, **changes: object):
    item = offer(**changes)
    return screen_offer(item, JobFacts.from_normalized_job(item, sector=SECTOR), config or candidate())


def passes(config: CandidateConfig | None = None, **changes: object) -> bool:
    return screen(config, **changes).decision is not PreFilterDecision.REJECT


@pytest.mark.parametrize(
    ("title", "family"),
    [
        ("Product Engineer", "product engineering"),
        ("Graduate Product Engineer", "product engineering"),
        ("Software Engineer, Product", "product engineering"),
        ("Product Engineer - AI Finance", "product engineering"),
        ("Ingeniero de producto", "product engineering"),
        ("Forward Deployed Engineer", "forward deployed engineering"),
        ("Forward Deploy Engineer - EMEA", "forward deployed engineering"),
        ("FDE | Finance", "forward deployed engineering"),
        ("Founding Engineer @ AI Legal Tech", "founding engineering"),
        ("Founding Full Stack Engineer", "founding engineering"),
        ("AI Engineer", "applied AI engineering"),
        ("AI/ML Engineer (m/f/d)", "applied AI engineering"),
        ("Applied AI Engineer", "applied AI engineering"),
        ("Agentic Software Engineer", "applied AI engineering"),
        ("Full Stack AI Developer", "applied AI engineering"),
        ("Ingeniero de IA", "applied AI engineering"),
    ],
)
def test_target_titles(title: str, family: str) -> None:
    result = classify_role_family(title, SECTOR)
    assert (result.fit, result.family) == ("TARGET", family)


@pytest.mark.parametrize(
    "title",
    [
        "Senior Product Engineer",
        "Lead Forward Deployed Engineer",
        "Staff AI Engineer",
        "AI Architect",
        "Software Engineer III",
        "Product Manager",
        "Product Designer",
        "Sales Engineer",
        "AI Engineer Intern",
        "Working Student AI Engineer",
        "Freelance AI Engineer",
        "DevOps Engineer AI Platform",
        "Data Engineer - AI Pipelines",
        "Storage Engineer, AI Cluster",
        "Forward Deployed Banker",
        "Founding Robotics Engineer",
        "QA Engineer",
        "iOS Developer",
        "Embedded Software Engineer",
        "Account Executive",
        "Chef",
    ],
)
def test_other_titles_are_not_targets(title: str) -> None:
    assert classify_role_family(title, SECTOR).fit == "NON_TARGET"


@pytest.mark.parametrize("title", ["Backend Engineer", "Full-Stack Developer", "Software Engineer II", "Desarrollador Java"])
def test_generic_software_titles_need_evidence(title: str) -> None:
    assert classify_role_family(title, SECTOR).fit == "POTENTIALLY_RELEVANT"
    assert passes(title=title)
    assert not passes(title=title, description=PLAIN_TEXT)


def test_the_stack_never_decides_between_modern_languages() -> None:
    for stack in ("Python", "TypeScript and React", "Java and Spring", "Go (golang)", "Rust", "Kotlin"):
        assert passes(description=PRODUCT_TEXT.replace("TypeScript, React and Python", stack))


def test_a_different_discipline_is_rejected() -> None:
    assert not passes(title="AI Developer (Salesforce Apex)")
    only_other = PRODUCT_TEXT.replace("TypeScript, React and Python", "PHP and WordPress").replace("LLM agents", "forms")
    assert not passes(description=only_other)


def test_consultancies_never_pass_even_with_a_target_title() -> None:
    result = screen(title="Forward Deployed Engineer", company_name="Capgemini Engineering")
    assert result.decision is PreFilterDecision.REJECT
    assert "consultancy" in result.reasons[0]


def test_corporations_pass_only_with_a_target_title() -> None:
    assert not passes(title="Software Engineer", company_name="Amazon (Madrid)")
    assert passes(title="Forward Deployed Engineer", company_name="Amazon (Madrid)")


def test_company_names_match_by_whole_words() -> None:
    assert company_in("ING España", ["ING"])
    assert company_in("Mistral.ai", ["Mistral"])
    assert company_in("Scaleai", ["Scale AI"])
    assert not company_in("Ingenia", ["ING"])
    assert not company_in(None, ["ING"])


def test_trusted_companies_may_use_other_engineering_titles() -> None:
    assert passes(title="SDK Engineer - Python", company_name="Supabase", description=PLAIN_TEXT)
    assert not passes(title="SDK Engineer - Python", company_name="Acme")


def test_consultancy_work_in_the_text_is_rejected() -> None:
    text = PRODUCT_TEXT + "This is a consulting firm and you will work on client projects."
    assert not passes(description=text)


def test_years_of_experience_limits() -> None:
    def text(years: int) -> str:
        return f"Requirements:\n- {years}+ years of experience in software engineering.\n{PRODUCT_TEXT}"

    assert passes(description=text(4))
    assert not passes(description=text(5))
    assert passes(title="Backend Engineer", description=text(3))
    assert not passes(title="Backend Engineer", description=text(4))


def test_moving_needs_a_target_role_with_product_or_ai_work() -> None:
    berlin = {"location": "Berlin", "remote_policy": "ONSITE"}
    assert passes(**berlin)
    assert not passes(title="Full-Stack Developer", **berlin)
    assert not passes(description=PLAIN_TEXT, **berlin)


ENGLISH = "You are fluent in English."
OPEN = {"relocation_open_countries": ["Ireland", "Malta", "Switzerland"]}


@pytest.mark.parametrize(
    ("changes", "accepted"),
    [
        ({"location": "Berlin"}, False),
        ({"location": "Berlin", "description": f"{PRODUCT_TEXT}\n{ENGLISH}"}, True),
        ({"location": "Berlin", "description": f"{PRODUCT_TEXT}\nFluent English and Polish."}, False),
        ({"location": "Tampere", "remote_policy": None}, False),  # a place we do not know is not an open country
        ({"location": "Dublin"}, True),
        ({"location": "Zurich"}, True),
        ({"location": "Barcelona"}, True),
        ({"location": "Paris; Zurich"}, True),
        ({"location": "Hybrid", "remote_policy": None}, True),  # not a place: the evaluator reads the text
        ({"location": "Remote — Germany", "remote_policy": "REMOTE"}, True),
        ({"location": "Remote - Germany", "remote_policy": None}, True),
    ],
)
def test_moving_to_other_countries_needs_a_text_that_says_english_is_enough(
    changes: dict[str, object], accepted: bool
) -> None:
    assert passes(candidate(**OPEN), **{"remote_policy": "ONSITE", **changes}) is accepted
    assert passes(**{"remote_policy": "ONSITE", **changes})  # off unless the person lists countries


VISA = {"visa_sponsorship_countries": ["United Kingdom", "United States"]}


@pytest.mark.parametrize(
    ("location", "sentence", "accepted"),
    [
        ("San Francisco", "Visa sponsorship is available.", True),
        ("London, United Kingdom", "We can sponsor your visa.", True),
        ("New York", "", False),
        ("New York", "We are unable to sponsor visas.", False),
        ("New York", "We can sponsor visas to Germany.", False),  # said about another office
        ("Toronto, Canada", "Visa sponsorship is available.", False),  # not a country the person listed
    ],
)
def test_a_country_that_needs_a_visa_counts_only_when_the_offer_sponsors_it(location, sentence, accepted) -> None:
    offered = {"location": location, "remote_policy": "ONSITE", "description": f"{PRODUCT_TEXT}\n{sentence}"}
    result = screen(candidate(**VISA, **OPEN), **offered)
    assert (result.decision is not PreFilterDecision.REJECT) is accepted
    if accepted:  # an offer to sponsor is not a visa: it stays unconfirmed, so it never reaches APPLY
        assert result.signals.geography.status is SignalStatus.UNKNOWN
    assert not passes(candidate(**OPEN), **offered)  # off unless the person lists countries
    assert not passes(candidate(**VISA, relocation_willingness=False), **offered)


def test_the_profile_can_lower_the_years_accepted() -> None:
    # 1 year of experience and a tolerance of 2.5: "3 years" and "more than 3 years" pass, "4 years" does not.
    config = candidate(experience_floor_shortfall_tolerance=2.5, experience_range_shortfall_tolerance=2.5)

    def text(years: str) -> str:
        return f"Requirements:\n- {years} years of experience in software engineering.\n{PRODUCT_TEXT}"

    assert passes(config, description=text("3+"))
    assert passes(config, description=text("3-5"))
    assert passes(config, description=text("More than 3"))
    assert not passes(config, description=text("4+"))
    assert not passes(config, description=text("4-6"))


def test_changing_a_filter_reuses_the_paid_answer_and_changing_what_the_evaluator_reads_does_not(tmp_path) -> None:
    cache = DecisionCache(tmp_path / "cache.json")

    def key(config: CandidateConfig, **changes: object) -> str:
        return cache.key_for(opportunities._prepare_offer(offer(**changes), config, engine_identity="e").context, "e")

    paid = key(candidate())
    assert key(candidate(**OPEN, **VISA)) == paid
    assert key(candidate(experience_floor_shortfall_tolerance=2.5, excluded_companies=["Other"])) == paid
    assert key(candidate(preferred_technologies=["Rust"])) != paid
    assert key(candidate(), description=PRODUCT_TEXT + "Now in Lisbon.") != paid


def test_the_open_countries_join_the_fingerprint_only_when_set() -> None:
    plain = opportunities._config_fingerprint(candidate(), "engine")
    assert opportunities._config_fingerprint(candidate(relocation_open_countries=[]), "engine") == plain
    assert opportunities._config_fingerprint(candidate(**OPEN), "engine") != plain
    assert opportunities._config_fingerprint(candidate(visa_sponsorship_countries=[]), "engine") == plain
    assert opportunities._config_fingerprint(candidate(**VISA), "engine") != plain


@pytest.mark.parametrize(
    ("location", "policy", "moving"),
    [
        ("Madrid", "HYBRID", False),
        ("Madrid", None, False),
        ("Barcelona", "HYBRID", True),
        ("Berlin", None, True),
        ("España", None, False),
        ("Remote — Europe", "REMOTE", False),
        ("Remote — Spain, Germany", "REMOTE", False),
        ("Remote — Germany", "REMOTE", True),
        ("Remote", None, False),
        (None, None, False),
    ],
)
def test_what_counts_as_moving(location: str | None, policy: str | None, moving: bool) -> None:
    item = offer(location=location, remote_policy=policy)
    config = candidate()
    result = screen_offer(item, JobFacts.from_normalized_job(item, sector=SECTOR), config)
    assert needs_relocation(item, result, config) is moving


def test_a_snippet_is_enough_only_for_a_target_title_that_needs_no_move() -> None:
    snippet = PRODUCT_TEXT[:400]
    assert passes(description=snippet, location="España", remote_policy=None)
    assert not passes(description=snippet, location="Berlin", remote_policy="ONSITE")
    assert not passes(title="Backend Engineer", description=snippet)
    assert not passes(description=None)


def test_languages_the_person_does_not_speak_are_rejected() -> None:
    assert not passes(title="Forward Deployed Engineer - French Speaking")
    assert not passes(description=PRODUCT_TEXT + "Fluent German is required for this position.")
    assert passes(title="Forward Deployed Engineer - Spanish Speaking")


def test_a_yearly_salary_too_low_to_be_real_counts_as_unpublished() -> None:
    broken = {"salary_min": 480, "salary_max": 720, "currency": "EUR", "salary_period": "YEAR"}
    result = screen(**broken)
    assert result.decision is not PreFilterDecision.REJECT
    assert result.signals.salary.evaluation.value == "UNKNOWN"
    assert not passes(**{**broken, "salary_min": 20000, "salary_max": 24000})


def test_other_sectors_are_not_affected() -> None:
    assert get_template("software").template.focus is None
    config = candidate(sector="software")
    item = offer(title="Backend Engineer", company_name="Capgemini", description=PLAIN_TEXT)
    result = screen_offer(item, JobFacts.from_normalized_job(item), config)
    assert result.decision is not PreFilterDecision.REJECT


def test_priority_uses_the_sector_weights() -> None:
    signals = {name: {"value": 0.0} for name in opportunities.PRIORITY_WEIGHTS}
    signals["role_relevance"] = {"value": 1.0}
    assert opportunities._priority(signals) == 15
    assert opportunities._priority(signals, SECTOR) == 25


def test_priority_weights_must_sum_to_one() -> None:
    raw = get_template(SECTOR).template.model_dump(mode="json")
    raw["priority_weights"] = {"role_relevance": 0.5}
    with pytest.raises(ValueError, match="sum to 1.0"):
        SectorTemplate.model_validate(raw)


def test_changing_the_focus_lists_changes_the_configuration_fingerprint(monkeypatch: pytest.MonkeyPatch) -> None:
    config = candidate()
    before = opportunities._config_fingerprint(config, "engine")
    monkeypatch.setattr(get_template(SECTOR).template.focus, "services_companies", ["Someone Else"])
    assert opportunities._config_fingerprint(config, "engine") != before


def test_a_remote_role_limited_to_another_country_loses_the_relocation_points() -> None:
    config = candidate()

    def labels(**changes: object) -> list[str]:
        prepared = opportunities._prepare_offer(offer(**changes), config, engine_identity="test")
        return [label for _points, label in opportunities._relocation_adjustment(prepared.context)]

    assert labels() == []
    assert labels(location="Remote — Germany", remote_policy="REMOTE") == ["requiere mudanza (−15)"]
