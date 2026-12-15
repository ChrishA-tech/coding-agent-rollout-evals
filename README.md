# Coding Agent Rollout Evals

A deployment readiness evaluation harness for rolling out a coding
agent to a startup engineering team. It fetches live public GitHub
signals at run time, scores readiness, runs guardrail checks on real
pull request diffs, and returns a GO, PILOT or NO-GO gate decision
with reasons. A startup deployment playbook sits alongside the code.

## Live data only

Every number comes from the public GitHub API fetched at run time:
repository metadata, recent closed pull requests, CI check runs on
the default branch head, repository contents, and real file changes
from sampled merged pull requests. There is no synthetic, simulated
or generated data. Unit test fixtures are tiny test-only stubs and
are never presented as project data or metrics. When the live source
fails, for example on rate limit, the run fails loudly with the
reset time instead of falling back to fake data.

## What it checks

| Signal | Live source | Weight |
|---|---|---:|
| CI health | Check runs on default branch head | 25 |
| Merge rate | Recent closed pull requests | 20 |
| Test presence | Test files in sampled merged pull requests | 20 |
| Rollout docs | README, CONTRIBUTING, CODEOWNERS, SECURITY | 15 |
| Activity | Days since last push | 10 |
| Issue load | Open issues relative to stars | 10 |

Guardrail checks on real diffs: secret patterns, large changes over
500 lines, missing patches the API did not return, and whether test
files were touched. A possible secret pattern is a hard NO-GO.

Unknown signals score zero. CI health is never assumed.

## Model interface, honestly

Model patch generation evaluation needs a model API key. Without
one, this harness runs deterministic checks on real data only and
never fakes model outputs. The report states whether a key is
configured, and estimates review tokens from real sampled patch
size at four characters per token, labelled as an estimate. Cost
needs an operator supplied price, so no price is invented.

## Run it

```bash
python3 rollout.py
python3 rollout.py owner/repo other/repo
python3 -m unittest discover -s tests
```

Optional: set `GITHUB_TOKEN` for a higher API rate limit. The
unauthenticated limit is 60 requests per hour per IP, and one
repository evaluation uses about six requests.

Outputs: `report.json` with full signals and `report.md` with the
gate table, reasons, guardrail findings, API call count, latency
p50 and max, and remaining rate limit.

## Deployment playbook

`docs/deployment-playbook.md` covers pilot scope, sandboxing,
guardrails on every change, weekly success metrics against a human
baseline, the failure analysis loop, rollout and rollback, cost
controls, and named ownership. It is a plan, not a claim of past
customer deployments.

## Verified results

Live run on 15 Dec 2026, retrieved 05:10 UTC, GitHub public API.
Each repository was evaluated in its own run because the shared
unauthenticated rate limit was exhausted on some egress addresses.
That failure is itself a finding: production use needs a token.

| Repository | Score | Gate | CI pass fail | Merged of closed PRs | Test PRs |
|---|---:|---|---|---|---|
| psf/requests | 69.4 | PILOT | 50 0 | 4 of 30 | 1 of 3 |
| pallets/flask | 59.8 | PILOT | 50 0 | 4 of 30 | 2 of 3 |
| ChrishA-tech/ai-model-validation-toolkit | 48.8 | NO-GO | 2 0 | 0 of 0 | 0 of 0 |

| Check | Result |
|---|---|
| Tests | 16 tests pass, coverage 81% on rollout.py |
| API latency, requests run | 9 calls, p50 643.2 ms, max 1450.4 ms |
| API latency, flask run | 9 calls, p50 406.3 ms, max 1608.9 ms |
| Guardrail finding | Flask PR 6168 lockfile patch not returned by API, reported as not scanned |
| Docs finding | Flask and the toolkit repo show no CONTRIBUTING, CODEOWNERS or SECURITY in root or .github contents |

Error analysis from this run:

- Merge rate is harsh on mature projects. Only 4 of the 30 most
  recently updated closed pull requests were merged in both psf
  requests and pallets flask, because closed includes stale and
  rejected work. The signal is real but needs a time window and a
  human baseline before it drives a gate alone.
- A solo repository with no pull requests scores zero on merge and
  test presence, so the toolkit repo lands at NO-GO despite green
  CI. That is the gate working as designed for team rollout, and it
  shows exactly what to add first: pull request based workflow,
  CODEOWNERS, CONTRIBUTING and SECURITY docs.
- Docs detection only checks root and .github contents. A project
  keeping CONTRIBUTING under docs would be marked missing, so treat
  docs findings as prompts to verify, not proof of absence.
- Review comment counts are not returned by the pull request list
  endpoint. An earlier draft scored that field and silently got
  zeros, so the signal was removed and its weight moved to merge
  rate and test presence.
- Unauthenticated rate limits on shared egress addresses caused
  repeated 403 failures with moving reset times. The harness failed
  loudly each time and wrote no report, which is correct behaviour,
  and the fix is a token in CI and production use.

Live values change. Re-run `python3 rollout.py` for current numbers.

## Error handling and error analysis

- Rate limit or forbidden: run stops, reset time reported, no report
  written, no fake fallback.
- Malformed JSON, network failure and timeout: wrapped in one clear
  error type with the failing URL.
- Missing patch in a pull request file: reported as not scanned,
  never treated as clean.
- Unknown CI: scored zero with an explicit reason.
- Error analysis from the verified run is in the results section.

## Limitations

- Public repositories only without a token. Branch protection and
  review approval state need authenticated access, so they are not
  scored here.
- Review approval state needs one API call per pull request, so it is
  not scored. An earlier draft used review comment counts from the
  list endpoint, which does not return that field, so the signal was
  removed rather than kept as a silent zero.
- Guardrail secret scan is pattern based. It catches common shapes,
  not every credential format.
- Readiness score weights are a stated judgement, open to challenge,
  not a measured constant.

## Licence

MIT. See `LICENSE`.
