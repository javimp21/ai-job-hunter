"""Small explicit technology vocabulary used by the deterministic pre-filter."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from itertools import chain

from ai_job_hunter.sectors.engine import DATA_ENGINEERING_SECTOR


# Extend this table as tests and real source text show a need. Matching is by
# whole terms so, for example, Java does not match JavaScript.
_TECHNOLOGY_ALIASES: dict[str, tuple[str, ...]] = {
    "java": (r"\bjava\b",),
    "spring boot": (r"\bspring\s+boot\b",),
    "spring": (r"\bspring\b(?!\s+boot\b)",),
    "kotlin": (r"\bkotlin\b",),
    "scala": (r"\bscala\b",),
    "python": (r"\bpython\b",),
    "go": (r"\bgolang\b",),
    "typescript": (r"\btypescript\b",),
    "javascript": (r"\bjavascript\b",),
    "node.js": (r"\bnode(?:\.js|js)?\b",),
    "react": (r"\breact\b",),
    "angular": (r"\bangular\b",),
    "aws": (r"\baws\b|\bamazon\s+web\s+services\b",),
    "azure": (r"\bazure\b",),
    "gcp": (r"\bgcp\b|\bgoogle\s+cloud\s+platform\b",),
    "docker": (r"\bdocker\b",),
    "kubernetes": (r"\bkubernetes\b|\bk8s\b",),
    "postgresql": (r"\bpostgres(?:ql)?\b",),
    "mysql": (r"\bmysql\b",),
    "redis": (r"\bredis\b",),
    "kafka": (r"\bkafka\b",),
    "rabbitmq": (r"\brabbitmq\b|\brabbit\s*mq\b",),
    "c++": (r"(?<!\w)c\+\+(?!\w)",),
    "c#": (r"(?<!\w)c#(?!\w)",),
    ".net": (r"(?<!\w)\.net(?!\w)",),
}
_COMPILED_ALIASES = {
    canonical: tuple(re.compile(pattern, re.IGNORECASE) for pattern in patterns)
    for canonical, patterns in _TECHNOLOGY_ALIASES.items()
}
_DATA_ENGINEERING_ALIASES = {
    "sql": r"\bsql\b",
    "spark": r"\b(?:apache\s+spark|pyspark|spark)\b",
    "dbt": r"\bdbt\b",
    "airflow": r"\b(?:apache\s+)?airflow\b",
    "dagster": r"\bdagster\b",
    "prefect": r"\bprefect\b",
    "databricks": r"\bdatabricks\b",
    "snowflake": r"\bsnowflake\b",
    "bigquery": r"\b(?:google\s+)?bigquery\b",
    "redshift": r"\b(?:amazon\s+)?redshift\b",
    "clickhouse": r"\bclickhouse\b",
    "duckdb": r"\bduckdb\b",
    "trino": r"\btrino\b",
    "presto": r"\bpresto\b",
    "flink": r"\b(?:apache\s+)?flink\b",
    "apache beam": r"\bapache\s+beam\b",
    "hadoop": r"\bhadoop\b",
    "hive": r"\b(?:apache\s+)?hive\b",
    "iceberg": r"\b(?:apache\s+)?iceberg\b",
    "delta lake": r"\bdelta\s+lake\b",
    "synapse": r"\b(?:azure\s+)?synapse\b",
    "microsoft fabric": r"\bmicrosoft\s+fabric\b",
    "aws glue": r"\baws\s+glue\b",
    "terraform": r"\bterraform\b",
    "power bi": r"\bpower\s*bi\b",
    "looker": r"\blooker\b",
    "tableau": r"\btableau\b",
    "pandas": r"\bpandas\b",
    "polars": r"\bpolars\b",
}
_DATA_ENGINEERING_PATTERNS = {
    canonical: (re.compile(pattern, re.IGNORECASE),)
    for canonical, pattern in _DATA_ENGINEERING_ALIASES.items()
}
_GO_WORD = re.compile(r"\bgo\b", re.IGNORECASE)
_GO_DESCRIPTOR_AFTER = re.compile(
    r"^\s+(?:language|programming|developer|engineer|services?|backend)\b|"
    r"^\s+is\s+(?:required|a\s+must)\b",
    re.IGNORECASE,
)
_GO_DESCRIPTOR_BEFORE = re.compile(
    r"\b(?:written\s+in|built\s+with|using|experience\s+with)\s*$",
    re.IGNORECASE,
)
_REQUIRED_BEFORE = re.compile(
    r"\b(?:required|must\s+(?:have|possess)|mandatory|essential|"
    r"proficiency\s+in|strong\s+experience\s+with)\b",
    re.IGNORECASE,
)
_REQUIRED_AFTER = re.compile(
    r"^\s*(?:is\s+|are\s+)?(?:explicitly\s+)?required\b|"
    r"^\s*(?:is\s+)?a\s+must\b",
    re.IGNORECASE,
)
_OPTIONAL_CLAUSE = re.compile(
    r"\b(?:nice\s+to\s+have|a\s+plus|also\s+a\s+plus|bonus(?:\s+points?)?|preferred|desirable|"
    r"welcome\s+but\s+not\s+required|not\s+required|optional|valorable|deseable|se\s+valorar[aá]|"
    r"un\s+plus|como\s+extra|good\s+to\s+have)\b",
    re.IGNORECASE,
)
_OPTIONAL_HEADING = re.compile(
    r"^\s*(?:nice\s+to\s+have|good\s+to\s+have|bonus(?:\s+points?)?|preferred(?:\s+(?:skills|qualifications|experience))?|"
    r"desired(?:\s+(?:skills|qualifications|experience))?|additional\s+(?:skills|qualifications|experience)|"
    r"deseables?|valorables?|se\s+valorar[aá]|plus)\s*:?\s*$",
    re.IGNORECASE,
)
_PRIMARY_HEADING = re.compile(
    r"^\s*(?:requirements?|qualifications?|minimum\s+qualifications?|required(?:\s+(?:skills|qualifications|experience))?|"
    r"must\s+have|what\s+you(?:'ll|ll)?\s+(?:need|bring)|your\s+(?:profile|mission|role)|responsibilities|"
    r"about\s+the\s+role|requisitos|lo\s+que\s+buscamos|tu\s+perfil|tech\s+stack)\s*:?\s*$",
    re.IGNORECASE,
)

TECHNOLOGY_FAMILY: dict[str, str] = {
    "java": "language",
    "kotlin": "language",
    "scala": "language",
    "python": "language",
    "go": "language",
    "sql": "query_language",
    "typescript": "language",
    "javascript": "language",
    "c++": "language",
    "c#": "language",
    "node.js": "javascript_runtime",
    "react": "javascript_framework",
    "angular": "javascript_framework",
    "spring": "jvm_framework",
    "spring boot": "jvm_framework",
    "aws": "cloud",
    "azure": "cloud",
    "gcp": "cloud",
    "docker": "container_platform",
    "kubernetes": "container_platform",
    "terraform": "iac",
    "postgresql": "relational_database",
    "mysql": "relational_database",
    "redis": "key_value_database",
    "kafka": "message_broker",
    "rabbitmq": "message_broker",
    "spark": "data_processing",
    "flink": "data_processing",
    "apache beam": "data_processing",
    "hadoop": "data_processing",
    "hive": "data_processing",
    "trino": "data_processing",
    "presto": "data_processing",
    "aws glue": "data_processing",
    "airflow": "data_orchestration",
    "dagster": "data_orchestration",
    "prefect": "data_orchestration",
    "dbt": "data_transformation",
    "snowflake": "data_warehouse",
    "databricks": "data_warehouse",
    "bigquery": "data_warehouse",
    "redshift": "data_warehouse",
    "clickhouse": "data_warehouse",
    "duckdb": "data_warehouse",
    "iceberg": "data_warehouse",
    "delta lake": "data_warehouse",
    "synapse": "data_warehouse",
    "microsoft fabric": "data_warehouse",
    "power bi": "bi_tool",
    "looker": "bi_tool",
    "tableau": "bi_tool",
    "pandas": "python_data",
    "polars": "python_data",
    ".net": "dotnet",
}


def _technology_patterns(sector: str) -> Iterator[tuple[str, tuple[re.Pattern[str], ...]]]:
    extras = _DATA_ENGINEERING_PATTERNS if sector == DATA_ENGINEERING_SECTOR else {}
    return chain(_COMPILED_ALIASES.items(), extras.items())


def normalize_technology(value: str, *, sector: str = "software") -> str:
    """Map a known alias to a canonical term; normalize unknown skills gently."""

    normalized = " ".join(value.casefold().strip().split())
    for canonical, compiled_patterns in _technology_patterns(sector):
        if any(pattern.fullmatch(normalized) for pattern in compiled_patterns):
            return canonical
    alias_lookup = {
        "golang": "go",
        "nodejs": "node.js",
        "postgres": "postgresql",
        "k8s": "kubernetes",
        "google cloud platform": "gcp",
        "amazon web services": "aws",
        "pyspark": "spark",
        "apache spark": "spark",
        "apache airflow": "airflow",
        "apache flink": "flink",
        "apache iceberg": "iceberg",
        "apache hive": "hive",
        "powerbi": "power bi",
        "google bigquery": "bigquery",
        "amazon redshift": "redshift",
        "azure synapse": "synapse",
    }
    return alias_lookup.get(normalized, normalized)


def normalize_technology_list(values: Iterable[str], *, sector: str = "software") -> frozenset[str]:
    return frozenset(normalize_technology(value, sector=sector) for value in values if value.strip())


def extract_job_technologies(
    title: str,
    description: str | None,
    *,
    sector: str = "software",
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return explicitly mentioned and explicitly required technology names.

    A word ``Go`` is counted in a job title, or in description when the nearby
    text clearly identifies the language. Unlabeled prose such as "go and build"
    is intentionally ignored.
    """

    description_text = description or ""
    found: set[str] = set()
    required: set[str] = set()
    for canonical, patterns in _technology_patterns(sector):
        title_matches = [match for pattern in patterns for match in pattern.finditer(title)]
        description_matches = [
            match for pattern in patterns for match in pattern.finditer(description_text)
        ]
        if canonical == "go":
            title_matches.extend(
                match
                for match in _GO_WORD.finditer(title)
                if _is_contextual_go(title, match.start(), match.end())
            )
            description_matches.extend(
                match
                for match in _GO_WORD.finditer(description_text)
                if _is_contextual_go(description_text, match.start(), match.end())
            )
        if title_matches or description_matches:
            found.add(canonical)
        if any(_is_explicitly_required(description_text, match.start(), match.end())
               for match in description_matches):
            required.add(canonical)
    return tuple(sorted(found)), tuple(sorted(required))


def extract_primary_technologies(
    title: str,
    description: str | None,
    *,
    sector: str = "software",
) -> tuple[str, ...]:
    """Return technologies mentioned outside optional / 'nice to have' / 'a plus' clauses."""

    description_text = description or ""
    optional_ranges = _optional_section_ranges(description_text)
    found: set[str] = set()
    for canonical, patterns in _technology_patterns(sector):
        title_matches = [match for pattern in patterns for match in pattern.finditer(title)]
        description_matches = [
            match for pattern in patterns for match in pattern.finditer(description_text)
        ]
        if canonical == "go":
            title_matches.extend(
                match
                for match in _GO_WORD.finditer(title)
                if _is_contextual_go(title, match.start(), match.end())
            )
            description_matches.extend(
                match
                for match in _GO_WORD.finditer(description_text)
                if _is_contextual_go(description_text, match.start(), match.end())
            )
        if title_matches or any(
            not _is_optional_mention(description_text, match.start(), match.end(), optional_ranges)
            for match in description_matches
        ):
            found.add(canonical)
    return tuple(sorted(found))


def _optional_section_ranges(text: str) -> tuple[tuple[int, int], ...]:
    """Character ranges of sections headed 'Nice to have' / 'Preferred' / 'Bonus'."""

    if not text:
        return ()
    ranges: list[tuple[int, int]] = []
    in_optional = False
    section_start = 0
    pos = 0
    for line in text.splitlines(keepends=True):
        stripped = line.strip().lstrip("•*-–—# ")
        if len(stripped) <= 60:
            if _OPTIONAL_HEADING.match(stripped):
                if not in_optional:
                    in_optional = True
                    section_start = pos
            elif in_optional and _PRIMARY_HEADING.match(stripped):
                ranges.append((section_start, pos))
                in_optional = False
        pos += len(line)
    if in_optional:
        ranges.append((section_start, pos))
    return tuple(ranges)


def _is_optional_mention(
    text: str, start: int, end: int, optional_ranges: tuple[tuple[int, int], ...]
) -> bool:
    if any(low <= start < high for low, high in optional_ranges):
        return True
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    line = text[line_start : len(text) if line_end < 0 else line_end]
    rel_start = start - line_start
    rel_end = end - line_start
    # Protect dots inside names like Node.js and .NET when locating sentence boundaries.
    masked = re.sub(r"(?<=\w)\.(?=\w)", "_", line)
    sent_start = max(
        masked.rfind(".", 0, rel_start),
        masked.rfind("!", 0, rel_start),
        masked.rfind("?", 0, rel_start),
        masked.rfind(";", 0, rel_start),
    ) + 1
    sent_ends = [
        idx for sep in (".", "!", "?", ";") if (idx := masked.find(sep, rel_end)) >= 0
    ]
    sent_end = min(sent_ends) if sent_ends else len(line)
    sentence = line[sent_start:sent_end]
    return _OPTIONAL_CLAUSE.search(sentence) is not None


def _is_explicitly_required(text: str, start: int, end: int) -> bool:
    line_start = text.rfind("\n", 0, start) + 1
    prefix = text[max(line_start, start - 120) : start]
    # Periods inside names such as Node.js and .NET are not sentence breaks.
    prefix = re.sub(r"(?<=\w)\.(?=\w)", "", prefix)
    clause_break = max(prefix.rfind("."), prefix.rfind("!"), prefix.rfind("?"), prefix.rfind(";"))
    if _REQUIRED_BEFORE.search(prefix[clause_break + 1 :]):
        return True

    line_end = text.find("\n", end)
    suffix = text[end : end + 60 if line_end < 0 else min(line_end, end + 60)]
    return _REQUIRED_AFTER.search(suffix) is not None


def _is_contextual_go(text: str, start: int, end: int) -> bool:
    line_start = text.rfind("\n", 0, start) + 1
    prefix = text[max(line_start, start - 100) : start]
    clause_break = max(prefix.rfind("."), prefix.rfind("!"), prefix.rfind("?"), prefix.rfind(";"))
    before = prefix[clause_break + 1 :]
    if _REQUIRED_BEFORE.search(before) or _GO_DESCRIPTOR_BEFORE.search(before):
        return True
    line_end = text.find("\n", end)
    after = text[end : end + 50 if line_end < 0 else min(line_end, end + 50)]
    return _GO_DESCRIPTOR_AFTER.search(after) is not None
