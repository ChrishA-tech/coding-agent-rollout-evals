# Startup deployment playbook for a coding agent

How an applied AI engineer helps a startup engineering team deploy a
coding agent safely. This playbook pairs with the live readiness
evaluation in `rollout.py`. It is a plan, not a claim of past customer
deployments.

## Phase 0 - Readiness gate

- Run the live evaluation on the target repository.
- GO means expand the pilot. PILOT means one team, one repository,
  human review on every change. NO-GO means fix blockers first:
  failing CI, missing tests in merged changes, missing ownership docs,
  or a possible secret in a diff.
- Unknown signals score zero. Never assume CI health or test coverage
  that the live data does not show.

## Phase 1 - Pilot scope

- One repository, one team, low risk task classes first: test writing,
  documentation, small bug fixes with a failing test attached.
- Sandbox: agent runs in an isolated environment with no production
  credentials, network egress allowlisted, and write access only to a
  branch, never to the default branch.
- Every agent change lands as a pull request. A human approves. Branch
  protection requires CI green and at least one human review.

## Phase 2 - Guardrails on every change

- Secret pattern scan on the diff. A hit blocks merge and triggers
  rotation, because a leaked secret in history stays leaked.
- Size limit: large diffs are split or rejected. Review quality drops
  as diff size grows, so cap changed lines per pull request.
- Test requirement: behaviour changes must touch test files, and the
  new tests must fail without the change and pass with it.
- Dependency changes get extra review: lockfile diffs, new packages
  and licence changes are called out explicitly.

## Phase 3 - Success metrics, measured weekly

| Metric | Source | Healthy direction |
|---|---|---|
| Merge rate of agent pull requests | GitHub API | Rising, with review comments falling |
| Review latency | GitHub API timestamps | Falling |
| CI pass rate on agent branches | Check runs | At or above human baseline |
| Revert rate within 7 days | Git history | Near zero |
| Cost per merged change | Model usage logs | Falling as prompts and caching improve |
| Latency per task | Agent trace spans | p50 and p95 tracked, not just mean |

Compare against the human baseline from the same repository before the
pilot. A metric without a baseline is a vanity number.

## Phase 4 - Failure analysis loop

- Classify every rejected or reverted agent change: wrong scope,
  missing context, failing tests, style, security, or unclear task.
- Feed the top failure class into the next iteration: better task
  templates, repository context files, or tighter guardrails.
- Publish the failure table to the team weekly. Trust comes from
  visible failure handling, not from hiding misses.

## Phase 5 - Rollout and rollback

- Expand task classes only after two clean weeks on the current scope.
- Rollback is a feature flag on the agent integration plus reverting
  agent pull requests. No database migration should ever depend on
  agent output.
- Cost controls: per team monthly budget, per task token cap, alert at
  80 percent of budget, and a kill switch one named owner can pull.

## Ownership

- One named engineering owner for the rollout gate decision.
- One named owner for guardrail exceptions. Exceptions are logged
  with a reason and an expiry date.
- Weekly review of metrics, failures and cost with the pilot team.
