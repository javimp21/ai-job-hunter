# Job Domain

Rules for job discovery, filtering and decisions.

## Decision states

The system may classify opportunities as:

- APPLY
- REVIEW
- SKIP

Do not loosen APPLY thresholds merely to produce more APPLY results.

## Hard constraints

Respect current configured constraints for:

- geography;
- seniority;
- role relevance;
- other explicit candidate requirements.

Inspect current configuration before changing them.

## Explicit experience requirements

Experience years are extracted conservatively from public descriptions, independently of title seniority. Explicit upper bounds such as “up to 3 years” are not treated as minimum requirements. Section headings such as `Requirements`, `Required experience`, `Desired qualifications` and `Additional qualifications` preserve mandatory versus preferred provenance. The comparison runs before Jev and is rechecked when displaying cached opportunities or selecting notifications.

Candidate preferences configure two non-negative, candidate-relative tolerances:

- `experience_floor_shortfall_tolerance`: **2 years** by default;
- `experience_range_shortfall_tolerance`: **1 year** by default.

For a candidate with one year, a mandatory minimum of `3` or `3+` years is a **STRETCH / REVIEW**, while `3–5`, `3 to 5+`, or a minimum of `4+` years is **SKIP**. The stricter range tolerance is a search preference, not a claim that hiring requirements are universally rigid. Range upper endpoints are not automatically disqualifying maximums; an explicit “less than two years” is an upper bound, not a two-year minimum.

Preferred/nice-to-have years never become mandatory constraints. Missing/ambiguous experience, unknown candidate tenure, and unverified experience in a particular role/technology remain **UNKNOWN**. Both STRETCH and UNKNOWN cap the final decision at REVIEW, even with strong Jev signals; numeric fit never overrides other hard constraints.

The local feed shows the public requirement, evidence and any numerical shortfall. Telegram includes public requirements and generic concerns, never the candidate's years or numerical personal gap. UNKNOWN reviews are not globally hidden by this change.

Historical evaluations and notification ledger rows are preserved. The new prefilter version invalidates old semantic decisions; incompatible current requirements can still produce a read-only SKIP projection. Other legacy results remain STALE until a normal authorized evaluation/cache hit replaces them. No unproven legacy evidence migration or automatic external reevaluation is performed. `refresh --no-jev` still fetches live boards; it is not an offline backfill command. To renew specific stale or unevaluated jobs without fetching, use `reevaluate --job-id ... --max-jev-jobs N`: it prepares only the selected jobs' stored snapshots through the same evaluation loop as `refresh`, reuses current evaluations, never calls Jev for deterministic SKIPs, counts each Jev attempt before making it, and retries budget-deferred PENDING work because the selection is explicit. Old rows stay as history; `--dry-run` reports the plan without database, cache or Jev writes.

## Role families

The prefilter classifies the title (English or Spanish, accents ignored) into a role family. Only explicit title evidence is used; the description is left to Jev.

- **TARGET** — software, backend, platform or infrastructure engineering, including backend/software titles in an AI domain (`Software Engineer, AI`, `Backend Engineer - GenAI`), AI engineering (`AI`, `Applied AI`, `LLM`, `GenAI` engineer: software around models) and forward deployed engineering (`Forward Deployed Engineer`, `FDE`), both target families since 2026-10-04. `Back End` and `Fullstack` spellings match `Backend` and `Full Stack`.
- **POTENTIALLY_RELEVANT** — families whose fit depends on the actual work: data/analytics engineering, AI/ML platform, machine learning engineering, vision/NLP/deep-learning engineering, research engineering, and customer-facing engineering (field, solutions; often pre-sales). These are never rejected by title; the family adds a review reason, so they cannot PASS the prefilter on title alone. A Data Engineer is reviewed, not rejected, because platform/pipeline work can fit.
- **NON_TARGET** — hard SKIP without Jev: sales (`ventas`), HR, legal, marketing, design, finance, product, operations, unscoped applications, and titles without an engineering noun (`engineer`, `developer`, `ingeniero`, `desarrollador`, `programador`…) that are governance/risk/compliance, analyst, or scientist/researcher roles. A technical domain word such as `Security` or `Data` does not rescue them. ML research engineering (`ML Research Engineer`) is also non-target.
- **UNKNOWN** — other titles; the preferred-role signal still applies.

### Sectors with a focus

A sector template may have a `focus` section (today only `product_engineering`, "Producto e IA aplicada"), applied by `candidates/role_focus.py` after the usual checks. It exists for a search aimed at a few roles, where a matching title and stack are not enough:

- target titles (forward deployed, founding, product, applied AI) pass with a real description; generic software titles also need at least two kinds of evidence in the text (LLMs, agents, ownership, early stage, contact with users);
- the stack never ranks modern languages against each other; it only rejects a different discipline (PHP/WordPress, SAP, Salesforce, COBOL, .NET, embedded C/C++, native mobile);
- consultancies, outsourcing and staffing are rejected always, by name or by what the text says; large traditional companies pass only with a target title and lose `corporate_penalty` points;
- a role that needs a move (a remote role limited to other countries included) must have a target title and product or AI work, and loses the relocation points. There is no list of allowed companies;
- a portal snippet is accepted only for a target title that needs no move, and the alert says it is a snippet.

In any sector, `preferences.relocation_open_countries` lists the countries where an on-site or hybrid offer that needs a move is welcome as it is. In any other country the text must say that English or Spanish is enough ("fluent in English", "no German required"); a posting that is only written in English does not count. Remote offers are not affected, and a location that is just a work mode ("Hybrid") is left to the evaluator. Empty (the default) turns the rule off.

`preferences.visa_sponsorship_countries` lists countries where the person needs a visa. An offer there is kept only when its text says that the company sponsors one (`candidates/visa.py`): silence, a refusal, a transfer of an existing visa, a citizenship requirement or a sentence about another country do not count. An offer to sponsor is not a visa, so the geography stays UNKNOWN and the offer is at most a REVIEW; the alert tells the person to confirm it. It needs `relocation_willingness`. Empty (the default) turns the rule off.

Changing the `focus` section or the profile's limits changes the configuration fingerprint, so stored offers are screened again. That costs no evaluator calls: the answers are cached by what the evaluator reads (`docs/JEV.md`).

A yearly salary under 5,000 is treated as not published: some portals store "40-49k" as 480-588 a year.

Adding a family never relaxes APPLY: experience, geography, seniority and the Jev policy gates still apply.

## Priority

`priority` means review priority: a weighted mean of six Jev fit signals scaled to 0–100 (stack transferability 0.25, experience accessibility 0.20, role relevance 0.15, backend relevance 0.15, career value 0.15, requirements flexibility 0.10; observable role quality is not used because it does not separate SKIP from REVIEW), plus soft adjustments that never change eligibility:

- relocation outside the preferred locations −15;
- a published salary at or above the target +5 (≥ 2× target +10);
- stack: the posting names Java, Spring or Kotlin +5; Python/Go/Scala backend 0; JavaScript/TypeScript/Node/React without any of those −15, and −10 more when its explicitly required technologies include none of the candidate's or adjacent ones.

A sector template can replace the weights with its own `priority_weights` (they must add up to 1).

APPLY needs the Jev policy gates and an experience check that does not block it: a stated requirement that is met, or a posting that states no experience years at all (no mandatory, preferred or ambiguous requirement; Jev's experience accessibility must still be ≥ 0.60). A stated requirement that is unmet, a stretch or ambiguous keeps the job in REVIEW, and a cached recommendation without replayable Jev evidence keeps the stricter "met requirement only" rule (policy change 2026-10-04; prefilter version v5).

It is not:

- hiring probability;
- interview probability;
- model confidence.

## Unknown information

Use UNKNOWN when evidence is insufficient.

Do not infer:

- salary;
- seniority;
- remote eligibility;
- technologies;
- location compatibility;

without adequate evidence.

## Changes

Changes affecting filtering, seniority, geography or decisions require relevant regression tests.
