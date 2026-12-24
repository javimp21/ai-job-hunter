"""Screening for a person who hunts a few specific roles, driven by the ``focus`` section of the sector template.

The sector rules classify the title; this module then asks what the title alone cannot answer: who is hiring, what the
text shows about the work, and whether taking the job means moving. It only ever rejects, and every rejection says why.
A sector without a ``focus`` section is not affected.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from decimal import Decimal
from functools import lru_cache

from ai_job_hunter.candidates.exclusions import apply_exclusions
from ai_job_hunter.candidates.facts import JobFacts
from ai_job_hunter.candidates.prefilter import (
    VISA_OFFERED_REASON,
    JobPreFilterResult,
    PreFilterDecision,
    SignalStatus,
    _explicit_countries,
    countries_in_text,
    evaluate_job,
    remote_region_countries,
)
from ai_job_hunter.candidates.profile import CandidateConfig
from ai_job_hunter.candidates.stack_gate import apply_stack_gate
from ai_job_hunter.domain.normalized_job import NormalizedJob, RemotePolicy
from ai_job_hunter.sectors.engine import FocusSpec, get_template
from ai_job_hunter.services.job_language import (
    LANGUAGES,
    names_enough_language,
    required_foreign_language,
    spoken_languages,
    written_language,
)

_WORDS = re.compile(r"[^\W_]+", re.UNICODE)
_SPEAKING = re.compile(rf"\b({'|'.join(LANGUAGES)})[- ]speak(?:ing|er)\b", re.IGNORECASE)
_REMOTE_TEXT = re.compile(r"\b(?:remote|remoto|remota|anywhere|worldwide)\b", re.IGNORECASE)
# Some boards write only the work mode where the place goes ("Hybrid", "Distributed").
_NOT_A_PLACE = re.compile(
    r"(?:hybrid|distributed|flexible|in[- ]office|on-?site|multiple locations|various|h[ií]brido|presencial|[\s,;/()-])+",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class _CompiledFocus:
    spec: FocusSpec
    signals: dict[str, re.Pattern[str]]
    software_evidence: re.Pattern[str]
    modern_stack: re.Pattern[str]
    negative_stack: re.Pattern[str]
    services_work: re.Pattern[str]


@lru_cache(maxsize=32)
def _focus(sector: str) -> _CompiledFocus | None:
    spec = get_template(sector).template.focus
    if spec is None:
        return None
    return _CompiledFocus(
        spec=spec,
        signals={name: re.compile(pattern, re.IGNORECASE) for name, pattern in spec.signals.items()},
        software_evidence=re.compile(spec.software_evidence, re.IGNORECASE),
        modern_stack=re.compile(spec.modern_stack, re.IGNORECASE),
        negative_stack=re.compile(spec.negative_stack, re.IGNORECASE),
        services_work=re.compile(spec.services_work, re.IGNORECASE),
    )


def company_in(company: str | None, names: Iterable[str]) -> bool:
    """Whether the company name starts with one of the names, compared by whole words.

    "Capgemini" matches "Capgemini Engineering", and "ING" matches "ING España" but not "Ingenia".
    """

    words = _WORDS.findall((company or "").casefold())
    if not words:
        return False
    joined = "".join(words)
    for name in names:
        wanted = _WORDS.findall(name.casefold())
        if wanted and (words[: len(wanted)] == wanted or joined == "".join(wanted)):
            return True
    return False


def needs_relocation(offer: NormalizedJob, result: JobPreFilterResult, candidate: CandidateConfig) -> bool:
    """Whether the stated place means living somewhere else.

    An offer that names no place, or only the person's own country, does not say so.
    """

    if result.signals.preferred_location.status is SignalStatus.COMPATIBLE:
        return False
    location = offer.location or ""
    home = countries_in_text(candidate.profile.current_country)
    if _is_remote(offer):
        allowed = countries_in_text(location) | remote_region_countries(location)
        return bool(allowed) and bool(home) and not allowed & home
    if offer.remote_policy is None and _explicit_countries((location,)) & home:
        return False
    return bool(location) and bool(candidate.preferences.preferred_locations)


def _is_remote(offer: NormalizedJob) -> bool:
    location = offer.location or ""
    return offer.remote_policy is RemotePolicy.REMOTE or (
        offer.remote_policy is None and (not location or _REMOTE_TEXT.search(location) is not None)
    )


def relocation_language_rejection(
    offer: NormalizedJob, result: JobPreFilterResult, candidate: CandidateConfig
) -> str | None:
    """Why moving for this offer is out: the country is not an open one and the text does not say English is enough."""

    open_countries = candidate.preferences.relocation_open_countries
    if not open_countries or _is_remote(offer) or not needs_relocation(offer, result, candidate):
        return None
    location = offer.location or ""
    if _NOT_A_PLACE.fullmatch(location.strip()):
        return None  # nobody said where: the evaluator reads the text for that
    places = countries_in_text(location) | remote_region_countries(location)
    if places & (countries_in_text(candidate.profile.current_country) | countries_in_text(*open_countries)):
        return None
    if result.signals.geography.reason == VISA_OFFERED_REASON:
        return None  # the person chose that country knowing its language
    if names_enough_language(offer.description, spoken=spoken_languages(candidate.profile.languages)):
        return None
    return f"The offer means moving to '{location}' and does not say that English or Spanish is enough."


def focus_rejection(offer: NormalizedJob, result: JobPreFilterResult, candidate: CandidateConfig) -> str | None:
    """Why the offer is outside the person's focus, or ``None`` when it deserves a closer look."""

    focus = _focus(candidate.preferences.sector)
    if focus is None:
        return None
    spec = focus.spec
    title, description = offer.title, offer.description or ""
    text = f"{title}\n{description}"
    family = result.signals.role_family.family
    is_target = family in spec.target_families
    trusted = company_in(offer.company_name, spec.trusted_companies)

    if company_in(offer.company_name, spec.services_companies):
        return f"'{offer.company_name}' sells consultancy, staffing or gig work."
    if not is_target:
        if company_in(offer.company_name, spec.corporate_companies):
            return f"'{offer.company_name}' is a large corporation and the title is not one of the target roles."
        if family not in spec.generic_families and not trusted:
            return f"The title is not one of the target roles ({family})."

    moving = needs_relocation(offer, result, candidate)
    snippet_is_enough = is_target and not moving
    if len(description.strip()) < (spec.min_snippet_chars if snippet_is_enough else spec.min_description_chars):
        return "The offer has no full description, so nothing shows what the work is."
    if focus.negative_stack.search(title):
        return "The title names a technology outside the candidate's field."
    if len(_distinct(focus.negative_stack, description)) >= 2 and not focus.modern_stack.search(text):
        return "The offer only names technologies outside the candidate's field."
    if family in spec.evidence_families and not focus.software_evidence.search(text):
        return "Nothing in the text shows that this is software engineering work."
    if not trusted and len(_distinct(focus.services_work, description)) >= 2:
        return "The text describes consultancy or staffing work for clients."

    spoken = spoken_languages(candidate.profile.languages)
    language = (
        _language_in_title(title, spoken)
        or required_foreign_language(description, spoken=spoken)
        or written_language(description, spoken=spoken, title=title)
    )
    if language is not None:
        return f"The offer needs {language.capitalize()}, which the candidate does not speak."

    years = [item.minimum_years for item in result.signals.experience.mandatory if item.minimum_years is not None]
    limit = spec.target_max_years if is_target else spec.generic_max_years
    if years and max(years) > Decimal(limit):
        return f"The offer asks for {max(years):f} years, above the {limit} accepted for this kind of title."

    signals = [name for name, pattern in focus.signals.items() if pattern.search(text)]
    if not is_target and not trusted and len(signals) < spec.min_signals:
        return "A generic engineering title, and the text shows too little product, AI or small-team work."
    if moving and not (is_target and len(signals) >= spec.min_signals):
        return "The offer means moving, which is only worth it for a target role with clear product or AI work."
    return None


def screen_offer(offer: NormalizedJob, facts: JobFacts, candidate: CandidateConfig) -> JobPreFilterResult:
    """Every deterministic check on one offer: hard limits, the person's exclusions, strict stack and role focus."""

    preferences = candidate.preferences
    result = apply_stack_gate(
        apply_exclusions(evaluate_job(facts, candidate), offer.title, offer.company_name, preferences),
        offer.title,
        offer.description,
        preferences,
    )
    if result.decision is PreFilterDecision.REJECT:
        return result
    reason = focus_rejection(offer, result, candidate) or relocation_language_rejection(offer, result, candidate)
    if reason is None:
        return result
    return replace(result, decision=PreFilterDecision.REJECT, reasons=(reason, *result.reasons))


def _language_in_title(title: str, spoken: frozenset[str]) -> str | None:
    match = _SPEAKING.search(title)
    language = match.group(1).casefold() if match else None
    return language if language not in spoken else None


def _distinct(pattern: re.Pattern[str], text: str) -> set[str]:
    return {match.group().casefold() for match in pattern.finditer(text)}
