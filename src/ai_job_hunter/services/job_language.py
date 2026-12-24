"""Spoken-language requirements of a posting, relative to the languages the candidate speaks.

Two soft signals, never a rejection here (they lower the review priority; a sector with a focus does reject on them):

* the posting asks for another language as a requirement ("fluent German", "Dutch required"), unless
  the wording marks it as optional ("German is a plus") or the candidate speaks that language;
* the posting itself is written in another language (German, Dutch, French, a Nordic language), which
  almost always means the team works in it.

``names_enough_language`` answers the opposite question: whether the posting says that English or Spanish is enough.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

LANGUAGES = ("german", "dutch", "french", "swedish", "danish", "norwegian", "finnish", "italian", "portuguese")
_NAMES = "|".join(LANGUAGES)
_LEVEL = r"(?:fluent|fluency|proficien\w*|native|business[- ]level|business[- ]fluent|working knowledge|command|C1|C2|B2\+|mandatory|required|must|excellent|very good|strong|good|advanced)"
_REQUIRED_BEFORE = re.compile(rf"\b{_LEVEL}\b[^.;\n]{{0,40}}?\b({_NAMES})\b", re.IGNORECASE)
_REQUIRED_AFTER = re.compile(rf"\b({_NAMES})\b[^.;\n]{{0,30}}?\b(?:required|mandatory|fluent|fluency|proficien\w*|native|C1|C2|speaker)\b", re.IGNORECASE)
# Unambiguous requirement phrases written in the foreign language itself inside an otherwise English posting.
_NATIVE_REQUIRED = (
    ("german", re.compile(r"\b(?:sehr\s+gute|gute|flie[sß]ende[ns]?|verhandlungssichere[ns]?)\s+deutsch(?:kenntnisse)?\b|\bdeutschkenntnisse\b", re.IGNORECASE)),
    ("dutch", re.compile(r"\b(?:goede\s+beheersing\s+van\s+(?:de\s+)?nederlandse\s+taal|vloeiend\s+nederlands|nederlands\s+(?:is\s+)?vereist)\b", re.IGNORECASE)),
    ("french", re.compile(r"\b(?:ma[iî]trise\s+du\s+fran[cç]ais|fran[cç]ais\s+(?:courant|exig[eé]|requis))\b", re.IGNORECASE)),
    ("swedish", re.compile(r"\b(?:flytande\s+svenska|god\s+svenska\s+i\s+tal\s+och\s+skrift)\b", re.IGNORECASE)),
)
_OPTIONAL = re.compile(
    r"\b(?:plus|nice to have|advantage|asset|bonus|preferred|desirable|beneficial|appreciated|a plus|ideally|welcome|optional|von\s+vorteil|w[uü]nschenswert|een\s+pre|est\s+un\s+plus|meriterande)\b",
    re.IGNORECASE,
)

# "No German required", "German is not needed", "English or German": the language is named, but the job does not need it.
_ENOUGH = r"(?:English|Spanish|ingl[eé]s|español|castellano)"
_NOT_NEEDED = re.compile(
    rf"\b(?:no|without)\s+(?:{_NAMES})\b"
    rf"|\b(?:not|no|never|don['’]?t)\s+(?:need|have\s+to|required?|necessary)\b[^.;\n]{{0,25}}?\b(?:{_NAMES})\b"
    rf"|\b(?:{_NAMES})\b[^.;\n]{{0,25}}?\b(?:not|isn['’]?t)\s+(?:\w+\s+)?(?:required|needed|necessary|mandatory|a must)\b"
    rf"|\b{_ENOUGH}\s+(?:and/or|or)\s+(?:{_NAMES})\b|\b(?:{_NAMES})\s+(?:and/or|or)\s+{_ENOUGH}\b",
    re.IGNORECASE,
)
# English or Spanish named as the language of the job, not just mentioned ("English CV", "customers in English").
_ENOUGH_STATED = re.compile(
    rf"\b(?:fluen\w+|proficien\w+|native|bilingual|professional|business|working|strong|solid|excellent|good|great|high|"
    rf"advanced|confident|comfortable|full|command|written|spoken|speak\w*|verbal|level|C1|C2|B2|nivel|dominio|"
    rf"(?:company|official|main|common|office|corporate)\s+language)\b[^.;\n]{{0,40}}?\b{_ENOUGH}\b"
    rf"|\b{_ENOUGH}\b[^.;\n]{{0,40}}?\b(?:required|mandatory|must|essential|necessary|fluen\w+|proficien\w+|native|C1|C2|B2|"
    rf"skills?|level|spoken|written|first|only|enough|speaking\s+(?:team|company|environment|workplace|office|start-?up)|"
    rf"(?:working|company|official|main|common|office|corporate|business)\s+language|fluido|alto|avanzado|imprescindible)\b",
    re.IGNORECASE,
)
# Other languages of the places people move to. Case matters: "polish" is also an English verb.
_OTHER_NAMES = re.compile(
    r"\b(?:Polish|Czech|Slovak|Hungarian|Romanian|Bulgarian|Greek|Croatian|Serbian|Slovenian|Estonian|Latvian|Lithuanian|"
    r"Ukrainian|Russian|Turkish|Arabic|Hebrew|Catalan|Mandarin|Chinese|Japanese|Korean)\b"
)
_APPLICATION_PAPERS = re.compile(r"\b(?:cv|r[eé]sum[eé]|cover letter|application|documents)\b", re.IGNORECASE)

# Unambiguous job-title tokens written in a non-English, non-Spanish language.
_FOREIGN_TITLE_MARKERS = {
    "softwareentwickler": "german", "softwareentwicklerin": "german", "entwickler": "german", "entwicklerin": "german",
    "dateningenieur": "german", "datenentwickler": "german", "informatiker": "german", "informatikerin": "german",
    "wirtschaftsprüfer": "german", "buchhalter": "german", "buchhalterin": "german", "steuerberater": "german",
    "sachbearbeiter": "german", "sachbearbeiterin": "german", "werkstudent": "german", "praktikant": "german",
    "ontwikkelaar": "dutch", "boekhouder": "dutch", "medewerker": "dutch", "salarisadministrateur": "dutch", "beheerder": "dutch",
    "développeur": "french", "développeuse": "french", "ingénieur": "french", "ingénieure": "french",
    "comptable": "french", "trésorier": "french", "auditeur": "french", "contrôleur": "french",
    "utvecklare": "swedish", "systemutvecklare": "swedish", "mjukvaruutvecklare": "swedish", "ingenjör": "swedish", "dataingenjör": "swedish",
    "utvikler": "norwegian", "systemutvikler": "norwegian",
    "udvikler": "danish", "systemudvikler": "danish",
    "sviluppatore": "italian", "sviluppatrice": "italian", "ingegnere": "italian",
    "desenvolvedor": "portuguese", "desenvolvedora": "portuguese", "engenheiro": "portuguese", "engenheira": "portuguese",
    "programista": "polish", "inżynier": "polish",
}

# Frequent function words of each language; a text is "written in" a language when its words dominate
# the English ones by a wide margin.
_FUNCTION_WORDS = {
    "english": {"the", "and", "with", "you", "for", "our", "will", "are", "your", "have", "this", "that", "from", "team"},
    "spanish": {"el", "la", "los", "las", "de", "del", "en", "y", "que", "con", "para", "por", "una", "un", "se", "su",
                "sus", "es", "al", "como", "más", "no", "experiencia", "trabajo", "equipo", "empresa", "desarrollo"},
    "portuguese": {"não", "você", "vocês", "uma", "são", "também", "nós", "seu", "sua", "está", "ao", "aos", "às", "dos",
                   "das", "pelo", "pela", "empresa", "vaga", "trabalho", "experiência", "conhecimento", "desenvolvimento",
                   "equipa", "equipe", "e", "o", "os", "em", "na", "no", "com"},
    "italian": {"il", "lo", "gli", "della", "delle", "per", "con", "una", "che", "sono", "nel", "nella", "dei", "degli",
                "anche", "non", "più", "lavoro", "azienda", "esperienza", "squadra", "e", "di", "la", "le"},
    "polish": {"i", "w", "na", "z", "do", "się", "jest", "dla", "oraz", "nie", "jako", "pracy", "firma", "doświadczenie",
               "zespół", "będziesz", "naszym", "lub"},
    "german": {"und", "der", "die", "das", "mit", "für", "von", "sie", "wir", "ein", "eine", "nicht", "auf", "den", "zu"},
    "dutch": {"en", "het", "een", "van", "voor", "met", "wij", "je", "jij", "ons", "bij", "ook", "te", "naar", "zijn"},
    "french": {"et", "les", "des", "pour", "avec", "vous", "nous", "une", "dans", "sur", "votre", "notre", "est", "du"},
    "swedish": {"och", "att", "som", "för", "med", "vi", "är", "på", "du", "en", "ett", "av", "inom", "dig"},
    "danish": {"og", "til", "med", "som", "vi", "er", "på", "du", "en", "et", "af", "for", "dig", "hos"},
    "norwegian": {"og", "til", "med", "som", "vi", "er", "på", "du", "en", "et", "av", "for", "deg", "hos"},
    "finnish": {"ja", "on", "ei", "että", "kanssa", "meillä", "sinä", "olet", "työ", "tai", "myös", "joka"},
}
_WORD = re.compile(r"[a-zà-ÿäöåüß]+", re.IGNORECASE)
MIN_WORDS = 40


_ALIASES = {
    "aleman": "german", "deutsch": "german", "german": "german",
    "neerlandes": "dutch", "holandes": "dutch", "nederlands": "dutch", "dutch": "dutch",
    "frances": "french", "francais": "french", "french": "french",
    "sueco": "swedish", "svenska": "swedish", "swedish": "swedish",
    "danes": "danish", "dansk": "danish", "danish": "danish",
    "noruego": "norwegian", "norsk": "norwegian", "norwegian": "norwegian",
    "finlandes": "finnish", "suomi": "finnish", "finnish": "finnish",
    "italiano": "italian", "italian": "italian",
    "portugues": "portuguese", "portuguese": "portuguese",
}


def spoken_languages(entries: Iterable[str]) -> frozenset[str]:
    """Languages from a profile list such as ``["Spanish (native)", "alemán B1"]`` that postings may ask for."""

    found: set[str] = set()
    for entry in entries:
        folded = "".join(
            ch for ch in unicodedata.normalize("NFKD", entry.casefold()) if not unicodedata.combining(ch)
        )
        for word in re.findall(r"[a-z]+", folded):
            if word in _ALIASES:
                found.add(_ALIASES[word])
    return frozenset(found)


def required_foreign_language(description: str | None, *, spoken: frozenset[str] = frozenset()) -> str | None:
    """A spoken language the posting requires (not marked optional) and the candidate lacks, or None."""

    if not description:
        return None
    for pattern in (_REQUIRED_BEFORE, _REQUIRED_AFTER):
        for match in pattern.finditer(description):
            language = next(group for group in match.groups() if group and group.casefold() in LANGUAGES)
            if language.casefold() in spoken:
                continue
            window = description[max(0, match.start() - 60) : match.end() + 60]
            if _OPTIONAL.search(window) or _not_needed(language, _sentence_around(description, match)):
                continue
            return language.casefold()
    for language, pattern in _NATIVE_REQUIRED:
        if language in spoken:
            continue
        for match in pattern.finditer(description):
            window = description[max(0, match.start() - 60) : match.end() + 60]
            if _OPTIONAL.search(window):
                continue
            return language
    return None


def _sentence_around(text: str, match: re.Match[str]) -> str:
    start = max(text.rfind(mark, 0, match.start()) for mark in ".;\n") + 1
    ends = [end for mark in ".;\n" if (end := text.find(mark, match.end())) != -1]
    return text[start : min(ends, default=len(text))]


def _not_needed(language: str, sentence: str) -> bool:
    return any(language.casefold() in match.group().casefold() for match in _NOT_NEEDED.finditer(sentence))


def names_enough_language(description: str | None, *, spoken: frozenset[str] = frozenset()) -> bool:
    """Whether the posting says that English or Spanish is enough for the job.

    It must name one of them as the language of the job, or say that the local one is not needed, and ask for no other.
    A posting that is written in English but says nothing about languages does not count.
    """

    if not description or required_foreign_language(description, spoken=spoken) is not None:
        return False
    stated = _NOT_NEEDED.search(description) is not None
    for match in _ENOUGH_STATED.finditer(description):
        sentence = _sentence_around(description, match)
        if _APPLICATION_PAPERS.search(sentence):
            continue
        if _OTHER_NAMES.search(sentence) and not _OPTIONAL.search(sentence):
            return False
        stated = True
    return stated


def title_foreign_language(title: str | None, *, spoken: frozenset[str] = frozenset()) -> str | None:
    """The foreign language an unambiguous job-title word belongs to, or None."""

    if not title:
        return None
    for word in _WORD.findall(title.casefold()):
        language = _FOREIGN_TITLE_MARKERS.get(word)
        if language is not None and language not in spoken:
            return language
    return None


def _dominant_foreign_language(
    text: str, *, spoken: frozenset[str], min_words: int, min_score: float, min_ratio: float
) -> str | None:
    words = [word.casefold() for word in _WORD.findall(text)]
    if len(words) < min_words:
        return None
    scores = {
        language: sum(1 for word in words if word in vocabulary) / len(words)
        for language, vocabulary in _FUNCTION_WORDS.items()
    }
    best = max(scores, key=lambda language: scores[language])
    home = max(scores["english"], scores["spanish"])
    if best in {"english", "spanish"} or best in spoken or scores[best] < min_score or scores[best] < min_ratio * home:
        return None
    return best


def written_language(
    description: str | None,
    *,
    spoken: frozenset[str] = frozenset(),
    title: str | None = None,
) -> str | None:
    """The foreign language the posting is written in, or None when English, Spanish, spoken or unclear."""

    if description:
        whole = _dominant_foreign_language(description, spoken=spoken, min_words=MIN_WORDS, min_score=0.12, min_ratio=1.6)
        if whole is not None:
            return whole
        # Catch bilingual/mixed postings where an English header/footer dilutes a foreign-language job body.
        for block in re.split(r"\n\s*\n+|\n+", description):
            found = _dominant_foreign_language(block, spoken=spoken, min_words=25, min_score=0.14, min_ratio=1.8)
            if found is not None:
                return found
    return title_foreign_language(title, spoken=spoken)
