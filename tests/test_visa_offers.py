"""Which postings really offer to sponsor a visa (wordings taken from real postings)."""

from __future__ import annotations

import pytest

from ai_job_hunter.candidates.visa import visa_offers


@pytest.mark.parametrize(
    "text",
    [
        "Visa sponsorship is available",
        "- Visa sponsorship available",
        "Relocation support and visa sponsorship where applicable",
        "We offer visa sponsorship and will help you relocate to San Francisco",
        "- We can support with visa processes",
        "We'll sponsor your visa to move to the U.S.",
        "We do sponsor and take over sponsorship of employment visas for this role",
        "We can provide visa support for exceptional international applications",
        "Visa sponsorship: We do sponsor visas! However, we aren't able to successfully sponsor visas for every role and "
        "every candidate. But if we make you an offer, we will make every reasonable effort to get you a visa.",
        "We sponsor work visas. We can't guarantee sponsorship for every role.",
        "No matter where you live, we sponsor visas.",
    ],
)
def test_an_explicit_offer_counts(text: str) -> None:
    assert visa_offers(f"About the job.\n{text}\nApply now.")


@pytest.mark.parametrize(
    "text",
    [
        None,
        "",
        "We build software for hospitals.",
        "Visa sponsorship is not available for this role",
        "We are unable to sponsor or take over sponsorship of an employment visa at this time",
        "Must be authorized to work in the U.S. without visa sponsorship",
        "Future sponsorship for work authorization unavailable",
        "The company can support visa transfers but will not sponsor individuals for H-1B CAP applications",
        "Visa sponsorship available\nMust be a US citizen or have a permit (no visa sponsorship from outside the US)",
        "We sponsor visas. You must be a U.S. citizen for this position.",
        "Visa sponsorship eligibility is to be confirmed",
        "Visa sponsorship details were not provided",
        "You will work with executive sponsors and customers like Visa",
        "Company-sponsored lunch",
    ],
)
def test_silence_refusals_and_other_meanings_do_not(text: str | None) -> None:
    assert visa_offers(text) == ()
