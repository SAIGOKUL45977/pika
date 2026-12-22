# Internship role assessment evaluation

`cases.json` contains 25 **draft, unreviewed** role-relevance cases. Five titles
come from the 18 October incident; other examples are synthetic. Companies are
fictitious and pay/location details are deliberately incomplete. These are not
current opportunities, verified eligibility labels, or measured model results.

The first evaluation is role relevance only. `relevant` means the stated role
is connected to AI/DS or software development. It does not mean the student is
eligible, can relocate, can meet a deadline, or should accept the pay.
`needs_review` preserves ambiguous listings. Company branding alone should not
make a sales role relevant. Missing pay/location alone should not reject a clear
technical role. With title-only input, do not invent duties.

Before comparing providers, review the draft labels and reasons with the user,
freeze a reviewed copy, and keep that exact input and prompt for each model.
The production default remains `openai/gpt-oss-20b`; this PR makes no claim that
another model is better. No paid fallback or automatic cross-provider routing
is enabled. Some configured Groq models may not support strict JSON Schema;
unsupported requests become `needs_review` with `provider_error` diagnostics.

Record each case ID, model/version, decision, reason, validation outcome,
finish reason, elapsed time, and usage tokens. Report separately:

- False exclusions: reviewed `relevant` cases returned as `not_relevant`.
- False inclusions: reviewed `not_relevant` cases returned as `relevant`.
- Review rate, split into valid uncertainty and provider/format failures.
- Unsupported claims in reasons; latency and token use.

Inspect disagreements before choosing a default. Unit tests exercise API and
failure handling with simulated responses; they do not measure semantic model
quality. A live comparison requires an explicit run using available credentials
and the user's free/low-cost limits. This directory contains no live-call runner.

Project-generation evaluation is separate: generated starter code must run,
model names and dependencies must be supported, the next domain must match the
rotation, and guide claims must match the code/data. It is not covered by these
internship fixtures.
