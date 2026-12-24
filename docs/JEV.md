# Jev

## Principle

Use Jev when semantic judgment is actually required.

Do not make new Jev calls merely to inspect or test unrelated behavior.

## Prefer

When possible use:

1. persisted results;
2. cache;
3. fixtures;
4. mocks;
5. live Jev only when required.

## Tests

Offline tests must not silently perform live Jev calls.

Clearly distinguish:

- offline test;
- local smoke test;
- live fetch;
- live Jev.

## Decision pipeline

Do not move deterministic constraints into Jev without a concrete reason.

Do not change prompts/policies casually: inspect existing evaluations and regression coverage first.

## Choosing the evaluator

`DECISION_ENGINE` selects who answers the seven questions: `jev` (default) or `claude` (`CLAUDE_DECISION_MODEL`, `claude-haiku-5-5` by default). Both feed the same deterministic policy.

For a sector with a `focus`, Claude also returns an assessment: company type, whether the job can be done from the person's country, one sentence on why it fits, and red flags. It is stored in `jev_reasons.assessment`. It can only lower a decision (consultancy or staffing: SKIP; a place that is excluded: SKIP when the stated location was UNKNOWN, REVIEW otherwise) and never turns UNKNOWN geography into APPLY.

Every Claude attempt is written to `usage_events` before it is made. `CLAUDE_DECISION_DAILY_LIMIT` (40) caps attempts per person in 24 hours, failures included, and one offer is tried at most 3 times a day.

Measured on 2026-12-22 with 18 real offers of the `product_engineering` sector (one pass, small private set): Sonnet 5.6 and Jev order the good offers equally well. Sonnet also noticed limits written in the text that Jev scored high (a senior profile, people leadership, candidates only in American time zones). Haiku 5.5 scored almost everything too low and twice read a workplace in Germany as excluded. Four labels were corrected against the posting after reading what Sonnet flagged, which favours it; with the first labels Jev was ahead. Sonnet cost about $0.017 per offer and Haiku about $0.001. For this sector set `CLAUDE_DECISION_MODEL=claude-sonnet-5-6`.

`scripts/eval_golden.py` measures the screening offline against a private labelled set; with `--engine` it also measures an evaluator, which is a paid live call and needs authorization.

## Reusing paid answers

The decision cache is keyed by the engine, the rubric, the offer and the part of the profile that the evaluator reads (role, skills, projects, wanted roles and technologies, country, and salary when the offer states one). Limits that only filter offers are not part of the key: countries, years tolerated, muted companies and titles. Changing them screens every stored offer again, which is free, and applies today's checks and policy to the saved answer instead of asking again. A changed offer text or a changed skill list does ask again.

## Reporting

State explicitly when a result came from live Jev versus cached/fixture data.
