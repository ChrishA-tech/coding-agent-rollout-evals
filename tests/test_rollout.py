"""Unit tests. Fixtures are tiny test-only stubs, never project data."""

import json
import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import rollout


def stub_fetcher(routes):
    def fetch(url):
        for suffix, payload in routes.items():
            if url.endswith(suffix) or suffix in url:
                if isinstance(payload, tuple):
                    status, body = payload
                    return status, {"x-ratelimit-remaining": "59"}, body
                return 200, {"x-ratelimit-remaining": "59"}, json.dumps(
                    payload).encode()
        return 404, {}, b"{}"
    return fetch


def base_signals():
    return {
        "repo": "owner/name", "stars": 100, "open_issues": 1,
        "default_branch": "main", "days_since_push": 2,
        "prs_closed": 10, "prs_merged": 9,
        "prs_with_review_comments": 5,
        "ci_success": 8, "ci_failure": 0,
        "docs": {"README": True, "CONTRIBUTING": True,
                 "CODEOWNERS": True, "SECURITY": True},
        "prs_sampled_for_files": 3, "prs_with_tests": 3,
        "guardrail_findings": [], "sampled_patch_chars": 4000,
    }


class GuardrailTests(unittest.TestCase):
    def test_secret_pattern_flagged(self):
        scan = rollout.guardrail_scan([{
            "filename": "app.py", "changes": 3,
            "patch": "+key = 'AKIA1234567890ABCDEF'"}])
        self.assertTrue(any("possible secret" in item
                            for item in scan["findings"]))

    def test_test_file_and_large_change(self):
        scan = rollout.guardrail_scan([
            {"filename": "tests/test_app.py", "changes": 900,
             "patch": "+assert True"}])
        self.assertTrue(scan["test_touched"])
        self.assertTrue(any("large change" in item
                            for item in scan["findings"]))

    def test_missing_patch_reported_not_scanned(self):
        scan = rollout.guardrail_scan(
            [{"filename": "data.bin", "changes": 1}])
        self.assertTrue(any("not scanned" in item
                            for item in scan["findings"]))


class ScoreTests(unittest.TestCase):
    def test_healthy_repo_goes(self):
        scored = rollout.score_signals(base_signals())
        self.assertEqual(scored["gate"], "GO")
        self.assertGreaterEqual(scored["score"], 70)

    def test_unknown_ci_scores_zero_and_explains(self):
        signals = base_signals()
        signals["ci_success"] = signals["ci_failure"] = 0
        scored = rollout.score_signals(signals)
        self.assertEqual(scored["parts"]["ci_health"], 0.0)
        self.assertTrue(any("CI health unknown" in reason
                            for reason in scored["reasons"]))

    def test_secret_hard_blocks(self):
        signals = base_signals()
        signals["guardrail_findings"] = ["PR 1: possible secret in app.py"]
        self.assertEqual(rollout.score_signals(signals)["gate"], "NO-GO")

    def test_stale_repo_penalised(self):
        signals = base_signals()
        signals["days_since_push"] = 400
        scored = rollout.score_signals(signals)
        self.assertEqual(scored["parts"]["activity"], 0.0)


class ClientTests(unittest.TestCase):
    def test_rate_limit_fails_loudly(self):
        client = rollout.LiveClient(stub_fetcher(
            {"/repos/owner/name": (403, b"{}")}))
        with self.assertRaises(rollout.LiveDataError):
            client.get("/repos/owner/name")

    def test_malformed_json_fails_loudly(self):
        client = rollout.LiveClient(stub_fetcher(
            {"/repos/owner/name": (200, b"not json")}))
        with self.assertRaises(rollout.LiveDataError):
            client.get("/repos/owner/name")

    def test_404_allowed_returns_none(self):
        client = rollout.LiveClient(stub_fetcher({}))
        self.assertIsNone(client.get("/repos/owner/name/contents",
                                     allow_404=True))

    def test_network_failure_wrapped(self):
        def broken(url):
            raise rollout.LiveDataError("network failure")
        client = rollout.LiveClient(broken)
        with self.assertRaises(rollout.LiveDataError):
            client.get("/repos/owner/name")


class SignalTests(unittest.TestCase):
    def test_repo_signals_from_stubbed_live_shapes(self):
        now = datetime.now(timezone.utc)
        routes = {
            "/repos/owner/name/pulls?": [
                {"number": 1, "merged_at": "2026-12-01T00:00:00Z",
                 "review_comments": 2},
                {"number": 2, "merged_at": None, "review_comments": 0}],
            "/repos/owner/name/commits?": [{"sha": "abc"}],
            "/check-runs": {"check_runs": [
                {"status": "completed", "conclusion": "success"},
                {"status": "completed", "conclusion": "failure"},
                {"status": "in_progress", "conclusion": None}]},
            "/contents/.github": [{"name": "CODEOWNERS"}],
            "/pulls/1/files": [
                {"filename": "tests/test_app.py", "changes": 5,
                 "patch": "+assert True"}],
            "/repos/owner/name/contents": [
                {"name": "README.md"}, {"name": "CONTRIBUTING.md"},
                {"name": ".github"}],
            "/repos/owner/name": {
                "stargazers_count": 50, "open_issues_count": 2,
                "default_branch": "main",
                "pushed_at": now.strftime("%Y-%m-%dT%H:%M:%SZ")},
        }
        client = rollout.LiveClient(stub_fetcher(routes))
        signals = rollout.repo_signals(client, "owner/name", now=now)
        self.assertEqual(signals["prs_merged"], 1)
        self.assertEqual(signals["ci_success"], 1)
        self.assertEqual(signals["ci_failure"], 1)
        self.assertTrue(signals["docs"]["CODEOWNERS"])
        self.assertFalse(signals["docs"]["SECURITY"])
        self.assertEqual(signals["prs_with_tests"], 1)

    def test_token_estimate_labelled_rough(self):
        self.assertEqual(rollout.estimate_review_tokens(4000), 1000)

    def test_model_status_without_key_is_honest(self):
        old = os.environ.pop("OPENAI_API_KEY", None)
        try:
            status = rollout.model_status()
            self.assertFalse(status["configured"])
            self.assertIn("never fakes", status["note"])
        finally:
            if old is not None:
                os.environ["OPENAI_API_KEY"] = old


if __name__ == "__main__":
    unittest.main()


class ReportTests(unittest.TestCase):
    def test_evaluate_and_render_with_stub(self):
        routes = {
            "/pulls?": [{"number": 1,
                         "merged_at": "2026-12-01T00:00:00Z",
                         "review_comments": 1}],
            "/commits?": [{"sha": "abc"}],
            "/check-runs": {"check_runs": [
                {"status": "completed", "conclusion": "success"}]},
            "/pulls/1/files": [{"filename": "tests/test_a.py",
                                "changes": 2, "patch": "+x"}],
            "/contents": [{"name": "README.md"}],
            "/repos/owner/name": {
                "stargazers_count": 10, "open_issues_count": 0,
                "default_branch": "main",
                "pushed_at": "2026-12-14T00:00:00Z"},
        }
        report = rollout.evaluate(["owner/name"],
                                  fetcher=stub_fetcher(routes))
        self.assertEqual(report["results"][0]["gate"], "GO")
        text = rollout.render_markdown(report)
        self.assertIn("owner/name", text)
        self.assertIn("API calls", text)

    def test_latency_summary_empty(self):
        client = rollout.LiveClient(stub_fetcher({}))
        self.assertEqual(client.latency_summary()["calls"], 0)
