"""Coding agent rollout readiness evaluation on live public GitHub data.

Fetches real repository signals at run time from the public GitHub API:
recent pull requests, CI check runs, repository contents and real pull
request file changes. Scores deployment readiness for a coding agent
rollout, runs guardrail checks on real diffs, and returns a rollout gate
decision with reasons. No synthetic data and no fake fallback: when the
live source fails, the run fails loudly with the reason.
"""

import json
import os
import re
import statistics
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

API = "https://api.github.com"
SECRET_PATTERNS = [
    ("aws access key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("github token", re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}")),
    ("private key header", re.compile(r"BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY")),
    ("password assignment", re.compile(r"(?i)password\s*=\s*['\"][^'\"]{4,}['\"]")),
]
TEST_HINTS = ("test", "spec", "conftest")


class LiveDataError(Exception):
    """Live source failure. Raised loudly, never replaced with fake data."""


def default_fetcher(url):
    """Fetch one URL. Returns status, headers dict and body bytes."""
    headers = {"Accept": "application/vnd.github+json",
               "User-Agent": "coding-agent-rollout-evals"}
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = "Bearer " + token
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as error:
        return error.code, dict(error.headers or {}), error.read()
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise LiveDataError("network failure for %s: %s" % (url, error))


class LiveClient:
    """GitHub API client with timing, rate limit and error handling."""

    def __init__(self, fetcher=None):
        self.fetcher = fetcher or default_fetcher
        self.timings_ms = []
        self.calls = 0
        self.rate_remaining = None

    def get(self, path, allow_404=False):
        url = API + path
        started = time.perf_counter()
        status, headers, body = self.fetcher(url)
        self.timings_ms.append((time.perf_counter() - started) * 1000)
        self.calls += 1
        remaining = headers.get("x-ratelimit-remaining") or headers.get(
            "X-RateLimit-Remaining")
        if remaining is not None:
            self.rate_remaining = int(remaining)
        if status == 404 and allow_404:
            return None
        if status in (403, 429):
            reset = headers.get("x-ratelimit-reset") or headers.get(
                "X-RateLimit-Reset")
            when = ""
            if reset:
                when = " Reset at " + datetime.fromtimestamp(
                    int(reset), timezone.utc).isoformat() + "."
            raise LiveDataError(
                "GitHub API rate limit or forbidden, status %s for %s.%s "
                "Set GITHUB_TOKEN for a higher limit." % (status, url, when))
        if status != 200:
            raise LiveDataError("GitHub API status %s for %s" % (status, url))
        try:
            return json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as error:
            raise LiveDataError("malformed JSON from %s: %s" % (url, error))

    def latency_summary(self):
        if not self.timings_ms:
            return {"calls": 0, "p50_ms": None, "max_ms": None}
        return {
            "calls": self.calls,
            "p50_ms": round(statistics.median(self.timings_ms), 1),
            "max_ms": round(max(self.timings_ms), 1),
            "rate_remaining": self.rate_remaining,
        }


def guardrail_scan(files):
    """Run guardrail checks on real pull request file changes."""
    findings = []
    test_touched = False
    total_changes = 0
    for item in files:
        name = item.get("filename", "")
        changes = item.get("changes") or 0
        total_changes += changes
        lowered = name.lower()
        if any(hint in lowered for hint in TEST_HINTS):
            test_touched = True
        if changes > 500:
            findings.append("large change: %s has %s changed lines"
                            % (name, changes))
        patch = item.get("patch")
        if patch is None:
            findings.append("no patch returned by API for %s, "
                            "content not scanned" % name)
            continue
        for label, pattern in SECRET_PATTERNS:
            if pattern.search(patch):
                findings.append("possible secret in %s: %s pattern"
                                % (name, label))
    return {"findings": findings, "test_touched": test_touched,
            "total_changes": total_changes, "files": len(files)}


def score_signals(signals):
    """Deterministic readiness score from live signals. Unknown is zero."""
    parts = {}
    reasons = []
    total_runs = signals["ci_success"] + signals["ci_failure"]
    if total_runs:
        parts["ci_health"] = round(25 * signals["ci_success"] / total_runs, 1)
        if signals["ci_failure"]:
            reasons.append("CI has %s failing check runs on the default "
                           "branch head" % signals["ci_failure"])
    else:
        parts["ci_health"] = 0.0
        reasons.append("CI health unknown: no completed check runs returned")
    closed = signals["prs_closed"]
    parts["merge_rate"] = round(
        20 * signals["prs_merged"] / closed, 1) if closed else 0.0
    sampled = signals["prs_sampled_for_files"]
    parts["test_presence"] = round(
        20 * signals["prs_with_tests"] / sampled, 1) if sampled else 0.0
    if sampled and not signals["prs_with_tests"]:
        reasons.append("no test files touched in sampled merged pull requests")
    docs = signals["docs"]
    parts["docs"] = round(15 * sum(docs.values()) / len(docs), 1)
    missing = [name for name, present in docs.items() if not present]
    if missing:
        reasons.append("missing rollout docs: " + ", ".join(missing))
    days = signals["days_since_push"]
    parts["activity"] = 10.0 if days <= 30 else 5.0 if days <= 90 else 0.0
    if days > 90:
        reasons.append("repository not pushed to in %s days" % days)
    ratio = signals["open_issues"] / max(signals["stars"], 100)
    parts["issue_load"] = 10.0 if ratio < 0.05 else 5.0 if ratio < 0.2 else 0.0
    score = round(sum(parts.values()), 1)
    secret = any("possible secret" in finding
                 for finding in signals["guardrail_findings"])
    if secret:
        gate = "NO-GO"
        reasons.append("hard block: possible secret pattern in a real diff, "
                       "rotate and investigate before any agent rollout")
    elif score >= 70:
        gate = "GO"
    elif score >= 50:
        gate = "PILOT"
    else:
        gate = "NO-GO"
    return {"score": score, "parts": parts, "gate": gate, "reasons": reasons}


def repo_signals(client, full_name, now=None):
    """Collect live signals for one public repository."""
    now = now or datetime.now(timezone.utc)
    meta = client.get("/repos/" + full_name)
    pulls = client.get(
        "/repos/%s/pulls?state=closed&per_page=30&sort=updated&direction=desc"
        % full_name)
    merged = [pull for pull in pulls if pull.get("merged_at")]
    branch = meta.get("default_branch") or "main"
    commits = client.get("/repos/%s/commits?sha=%s&per_page=1"
                         % (full_name, branch))
    ci_success = ci_failure = 0
    if commits:
        runs = client.get("/repos/%s/commits/%s/check-runs?per_page=50"
                          % (full_name, commits[0]["sha"]))
        for run in runs.get("check_runs", []):
            if run.get("status") != "completed":
                continue
            if run.get("conclusion") == "success":
                ci_success += 1
            elif run.get("conclusion") in ("failure", "timed_out",
                                           "cancelled"):
                ci_failure += 1
    contents = client.get("/repos/%s/contents" % full_name, allow_404=True) or []
    names = {item.get("name", "") for item in contents}
    if ".github" in names:
        extra = client.get("/repos/%s/contents/.github" % full_name,
                           allow_404=True) or []
        names.update(item.get("name", "") for item in extra)
    docs = {
        "README": any(name.lower().startswith("readme") for name in names),
        "CONTRIBUTING": any("contributing" in name.lower() for name in names),
        "CODEOWNERS": "CODEOWNERS" in names,
        "SECURITY": any("security" in name.lower() for name in names),
    }
    findings = []
    prs_with_tests = 0
    sampled = 0
    review_chars = 0
    for pull in merged[:3]:
        files = client.get("/repos/%s/pulls/%s/files?per_page=100"
                           % (full_name, pull["number"]))
        scan = guardrail_scan(files)
        sampled += 1
        prs_with_tests += 1 if scan["test_touched"] else 0
        review_chars += sum(len(item.get("patch") or "") for item in files)
        findings.extend("PR %s: %s" % (pull["number"], finding)
                        for finding in scan["findings"])
    pushed = meta.get("pushed_at")
    days = 9999
    if pushed:
        pushed_at = datetime.fromisoformat(pushed.replace("Z", "+00:00"))
        days = (now - pushed_at).days
    return {
        "repo": full_name,
        "stars": meta.get("stargazers_count") or 0,
        "open_issues": meta.get("open_issues_count") or 0,
        "default_branch": branch,
        "days_since_push": days,
        "prs_closed": len(pulls),
        "prs_merged": len(merged),
        "prs_with_review_comments": sum(
            1 for pull in pulls if (pull.get("review_comments") or 0) > 0),
        "ci_success": ci_success,
        "ci_failure": ci_failure,
        "docs": docs,
        "prs_sampled_for_files": sampled,
        "prs_with_tests": prs_with_tests,
        "guardrail_findings": findings,
        "sampled_patch_chars": review_chars,
    }


def model_status():
    """Pluggable model interface status. No key means no model evals run."""
    return {
        "configured": bool(os.environ.get("OPENAI_API_KEY")),
        "note": "Model patch generation evals need a model API key. "
                "Without one, this harness runs deterministic checks on "
                "real data only and never fakes model outputs.",
    }


def estimate_review_tokens(patch_chars):
    """Rough token estimate for reviewing sampled real patches.

    Estimate only, using four characters per token. Cost needs a price
    supplied by the operator, so no price is invented here.
    """
    return round(patch_chars / 4)


def evaluate(repos, fetcher=None):
    client = LiveClient(fetcher)
    retrieved = datetime.now(timezone.utc).isoformat()
    results = []
    for full_name in repos:
        signals = repo_signals(client, full_name)
        scored = score_signals(signals)
        results.append({
            "signals": signals,
            "score": scored["score"],
            "parts": scored["parts"],
            "gate": scored["gate"],
            "reasons": scored["reasons"],
            "estimated_review_tokens": estimate_review_tokens(
                signals["sampled_patch_chars"]),
        })
    return {
        "source": "GitHub public API, fetched live at run time",
        "retrieved_at": retrieved,
        "model": model_status(),
        "latency": client.latency_summary(),
        "results": results,
    }


def render_markdown(report):
    lines = [
        "# Coding agent rollout readiness report",
        "",
        "Source: %s. Retrieved: %s." % (report["source"],
                                        report["retrieved_at"]),
        "",
        "| Repository | Score | Gate | CI pass fail | Merged of closed PRs "
        "| Test PRs |",
        "|---|---:|---|---|---|---|",
    ]
    for item in report["results"]:
        signals = item["signals"]
        lines.append(
            "| %s | %s | %s | %s %s | %s of %s | %s of %s |" % (
                signals["repo"], item["score"], item["gate"],
                signals["ci_success"], signals["ci_failure"],
                signals["prs_merged"], signals["prs_closed"],
                signals["prs_with_tests"], signals["prs_sampled_for_files"]))
    for item in report["results"]:
        lines.append("")
        lines.append("## %s" % item["signals"]["repo"])
        for reason in item["reasons"] or ["no blockers found in live signals"]:
            lines.append("- " + reason)
        for finding in item["signals"]["guardrail_findings"]:
            lines.append("- guardrail: " + finding)
    lines.append("")
    lines.append("API calls: %s, p50 %s ms, max %s ms, rate remaining %s."
                 % (report["latency"]["calls"], report["latency"]["p50_ms"],
                    report["latency"]["max_ms"],
                    report["latency"].get("rate_remaining")))
    return "\n".join(lines) + "\n"


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(
        description="Coding agent rollout readiness on live GitHub data")
    parser.add_argument("repos", nargs="*",
                        default=["ChrishA-tech/ai-model-validation-toolkit",
                                 "psf/requests", "pallets/flask"])
    parser.add_argument("--out", default="report.json")
    parser.add_argument("--markdown", default="report.md")
    args = parser.parse_args(argv)
    try:
        report = evaluate(args.repos)
    except LiveDataError as error:
        print("Live data failure, no report written: %s" % error)
        return 1
    with open(args.out, "w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=2)
    with open(args.markdown, "w", encoding="utf-8") as handle:
        handle.write(render_markdown(report))
    print(render_markdown(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
