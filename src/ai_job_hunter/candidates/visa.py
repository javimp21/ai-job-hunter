"""What a posting says about sponsoring a visa for the person it hires.

Only an explicit offer counts. A posting that says nothing, that refuses, that only moves an existing visa or that asks
for citizenship gives no sentence. "We cannot sponsor every role" next to "we do sponsor visas" is still an offer.
"""

from __future__ import annotations

import re

_US_UK_DOTS = re.compile(r"\bU\.\s?([SK])\.?(?:A\.)?", re.IGNORECASE)
_SENTENCE_END = re.compile(r"[.;!?\n]+")
_NEGATION = (
    r"\b(?:no|not|never|cannot|unable|without|unavailable|unsponsored|(?:ca|wo|do|does|are|is)n['’]?t)\b"
    r"(?!\s+(?:matter|worry|problem))"
)
_REFUSED = re.compile(
    rf"{_NEGATION}[^.;!?\n]{{0,80}}\b(?:sponsor\w*|visas?)\b|\b(?:sponsor\w*|visas?)\b[^.;!?\n]{{0,80}}{_NEGATION}"
    r"|\bmust be (?:an? )?(?:US|UK|American|British) (?:citizen|national|person)\b"
    r"|\b(?:US|UK|American|British) citizenship (?:is )?(?:required|mandatory|needed)\b",
    re.IGNORECASE,
)
# "We aren't able to sponsor visas for every role", "we can't guarantee sponsorship": the company does sponsor.
_NOT_ALWAYS = re.compile(r"\b(?:every|each and|all (?:roles|candidates|positions)|guarantee\w*)\b", re.IGNORECASE)
_OFFERED = re.compile(
    # Case matters here: "executive sponsors at customers like Visa" is about the card company.
    r"\bsponsor(?:s|ing)?\b[^.;!?\n]{0,60}\b(?-i:visas?|Visas)\b"
    r"|\bvisa (?:sponsorship|support|assistance)\b[^.;!?\n]{0,60}"
    r"\b(?:available|offered|provided|included|yes|where applicable|for (?:eligible|qualified|exceptional|the right))\b"
    r"|\b(?:offer|provide|including|include|relocation(?: support| assistance)?(?: and|,| &))s?\s+(?:\w+\s+){0,3}?"
    r"visa (?:sponsorship|support|assistance)\b"
    r"|\b(?:support|help|assist)(?:s|ing)?\b[^.;!?\n]{0,30}\bvisa (?:process|application)\w*\b"
    r"|\bget you a (?:work )?visa\b"
    r"|^\W*(?:we )?(?:can |do |also )?(?:offer |provide )?sponsorship(?: is)?(?: available| offered| provided)\b"
    r"|\bwe (?:can |do |also )?(?:offer|provide) (?:full |work )?sponsorship\b",
    re.IGNORECASE,
)


def visa_offers(description: str | None) -> tuple[str, ...]:
    """The sentences where the company offers to sponsor a visa; empty when it refuses anywhere or says nothing."""

    if not description or not re.search(r"\b(?:sponsor|visa)", description, re.IGNORECASE):
        return ()
    offers: list[str] = []
    for raw in _SENTENCE_END.split(_US_UK_DOTS.sub(r"U\1", description)):
        sentence = " ".join(raw.split())
        if _REFUSED.search(sentence):
            if _NOT_ALWAYS.search(sentence):
                continue
            return ()
        if _OFFERED.search(sentence):
            offers.append(sentence[:300])
    return tuple(dict.fromkeys(offers))
