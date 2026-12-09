"""Regression tests for the pre-release duty check.

Covers the behaviour requested by the duty desk:

* fixed samples (固定样例) and the weekly spot set (本周抽查) are both checked;
* rerunning the same check row never moves the ratio (deduplicated counts);
* a single failing fixed sample blocks publication even when every cherry-picked
  spot row passes, and the old release plus the check result are retained;
* every ratio is labelled with the cohort it was computed from;
* 2000 spot rows stay well inside the 10 second budget;
* concurrent check-bearing publishes admit exactly one winner.
"""

import http.client
import json
import resource
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from pathlib import Path
from threading import Thread

from app.access import Actor
from app.domain.contracts import DEMOS, POLICY
from app.errors import BusinessError, Conflict, Forbidden
from app.http_api import create_server
from tests.support import CatalogCase, EDITOR, PUBLISHER, VIEWER, nonempty_example

DUTY_BAD_POLICY = {**POLICY, "urgent_gain": 0, "duty_fixed_guard": True}

VIEW_TOKEN = "duty-viewer-token-0000000000001"
EDIT_TOKEN = "duty-editor-token-0000000000002"
PUBLISH_TOKEN = "duty-publisher-token-0000000000003"


def cherry_passing_spot():
    """Rows that all pass under DUTY_BAD_POLICY even though fixed sample 0 fails."""
    return [[DEMOS[1][0], DEMOS[1][1]],
            [DEMOS[2][0], DEMOS[2][1]],
            [DEMOS[3][0], DEMOS[3][1]]]


class DutyCheckReportTests(CatalogCase):
    def test_preview_covers_fixed_and_spot_with_labeled_ratios(self):
        self.seed()
        report = self.catalog.preview(EDITOR, {"spot_checks": [[DEMOS[0][0], "RF-TIDE"]]})
        groups = report["groups"]
        self.assertEqual(groups["fixed"]["total"], len(DEMOS))
        self.assertEqual(groups["fixed"]["matched"], len(DEMOS))
        self.assertTrue(groups["fixed"]["passed"])
        self.assertEqual(groups["fixed"]["label"], "固定样例")
        self.assertEqual(groups["spot"]["label"], "本周抽查")
        self.assertEqual(report["ratio_group"], "spot")
        self.assertEqual(report["ratio_basis"]["group"], "spot")
        self.assertIn("本周抽查", report["ratio_basis"]["note"] + report["summary"])
        self.assertTrue(report["release_allowed"])
        # Every per-group ratio carries its own provenance.
        for group in report["ratio_summary"]:
            self.assertIn(group["group"], {"fixed", "spot", "examples"})
            self.assertTrue(group["label"])

    def test_duplicate_reruns_are_counted_once_and_ratio_is_stable(self):
        self.seed()
        query, expected = nonempty_example()
        row = [query, expected]
        once = self.catalog.preview(EDITOR, {"spot_checks": [row]})
        repeated = self.catalog.preview(EDITOR, {"spot_checks": [row] * 2000})
        single = once["groups"]["spot"]
        many = repeated["groups"]["spot"]
        self.assertEqual((single["rows"], single["unique"], single["matched"], single["total"]),
                         (1, 1, 1, 1))
        self.assertEqual((many["rows"], many["unique"], many["duplicates"],
                          many["matched"], many["total"]), (2000, 1, 1999, 1, 1))
        self.assertEqual(many["ratio"], 1.0)
        # The headline ratio (legacy top-level view) is the deduplicated one.
        self.assertEqual(repeated["total"], 1)
        self.assertEqual(repeated["matched"], 1)
        self.assertEqual(once["ratio"], repeated["ratio"])
        # Re-running the whole check again yields the same displayed ratio.
        again = self.catalog.preview(EDITOR, {"spot_checks": [row] * 7})
        self.assertEqual(again["ratio"], repeated["ratio"])
        self.assertEqual(again["groups"]["spot"]["unique"], 1)

    def test_2000_spot_rows_finish_within_time_budget(self):
        self.seed()
        query, expected = nonempty_example()
        rows = [[query, expected]] * 2000
        started = time.perf_counter()
        report = self.catalog.preview(PUBLISHER, {"spot_checks": rows})
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 10.0, f"check took {elapsed:.2f}s")
        self.assertEqual(report["groups"]["spot"]["rows"], 2000)
        self.assertEqual(report["groups"]["spot"]["unique"], 1)

    def test_2000_distinct_spot_rows_are_all_evaluated(self):
        self.seed()
        rows = []
        for i in range(2000):
            query = {"region": ["lowbank", "hill", "outbound"][i % 3],
                     "topics": [["harbor"], ["traffic"], ["local"]][i % 3],
                     "air_minute": i % 10080,
                     "minutes": 1 + (i % 119)}
            rows.append([query, None])
        started = time.perf_counter()
        report = self.catalog.preview(EDITOR, {"spot_checks": rows})
        self.assertLess(time.perf_counter() - started, 10.0)
        spot = report["groups"]["spot"]
        self.assertEqual(spot["rows"], 2000)
        self.assertEqual(spot["unique"], 2000)
        self.assertEqual(len(spot["cases"]), 2000)

    def test_same_query_with_different_expected_is_two_cases(self):
        self.seed()
        query, top = nonempty_example()
        report = self.catalog.preview(EDITOR, {"examples": [[query, top], [query, "intentionally-wrong"]]})
        self.assertEqual(report["total"], 2)
        self.assertEqual(report["matched"], 1)
        self.assertEqual(report["ratio_group"], "examples")
        self.assertIn("examples", report["groups"])

    def test_fixed_sample_failure_blocks_publish_despite_all_passing_spot(self):
        generation = self.seed()
        bad_revision = self.edit("stage", {"policy": DUTY_BAD_POLICY}, "stage-duty-bad")["revision"]
        cherry = cherry_passing_spot()
        preview = self.catalog.preview(PUBLISHER, {"revision": bad_revision, "spot_checks": cherry})
        fixed = preview["groups"]["fixed"]
        spot = preview["groups"]["spot"]
        self.assertFalse(fixed["passed"])
        self.assertEqual((fixed["matched"], fixed["total"]), (3, 4))
        self.assertTrue(spot["passed"])
        self.assertEqual((spot["matched"], spot["total"]), (3, 3))
        self.assertFalse(preview["release_allowed"])
        # The report must spell out which cohort each ratio belongs to and
        # call out the disagreement.
        self.assertIn("不一致", preview["summary"])
        self.assertIn("固定样例", preview["summary"])
        self.assertIn("本周抽查", preview["summary"])

        with self.assertRaisesRegex(Conflict, "固定样例") as caught:
            self.edit("publish",
                      {"revision": bad_revision, "expected_generation": generation,
                       "spot_checks": cherry}, "publish-duty-blocked")
        details = caught.exception.details
        self.assertEqual(details["reason"], "fixed_samples_failed")
        self.assertFalse(details["groups"]["fixed"]["passed"])
        self.assertEqual(details["report"]["groups"]["fixed"]["matched"], 3)
        self.assertEqual(details["failures"], [
            {"expected": "RF-TIDE", "actual": "RF-CANAL", "pass": False}])

        # The old program stays live and fully searchable.
        self.assertEqual(self.catalog.status()["generation"], generation)
        live = self.catalog.search(VIEWER, DEMOS[0][0])
        self.assertEqual(live["generation"], generation)
        self.assertEqual(live["items"][0]["id"], "RF-TIDE")

        # The failed check result was retained server-side.
        runs = self.catalog.check_runs(PUBLISHER)["runs"]
        failed_publish = [run for run in runs
                          if run["kind"] == "publish" and run["revision"] == bad_revision]
        self.assertEqual(len(failed_publish), 1)
        self.assertFalse(failed_publish[0]["passed"])
        self.assertEqual((failed_publish[0]["fixed_matched"], failed_publish[0]["fixed_total"]), (3, 4))
        self.assertIn("groups", failed_publish[0]["report"])

    def test_good_fixed_and_spot_with_checksum_binding_publishes(self):
        generation = self.seed()
        staged = self.edit("stage", {"policy": {**POLICY, "duty_ok": True}}, "stage-duty-ok")["revision"]
        spot = [[query, expected] for query, expected in DEMOS] * 10
        payload = {"revision": staged, "expected_generation": generation,
                   "spot_checks": spot, "require_match": True}
        preview = self.catalog.preview(PUBLISHER, payload)
        self.assertEqual(preview["groups"]["spot"]["unique"], len(DEMOS))
        self.assertTrue(preview["release_allowed"])
        payload.update({"expected_high_water": preview["high_water"],
                        "expected_checksum": preview["checksum"],
                        "expected_preview_checksum": preview["preview_checksum"]})
        result = self.edit("publish", payload, "publish-duty-ok")
        self.assertGreater(result["generation"], generation)
        self.assertEqual(self.catalog.status()["generation"], result["generation"])
        runs = self.catalog.check_runs(PUBLISHER)["runs"]
        self.assertTrue(any(run["kind"] == "publish" and run["passed"]
                            and run["revision"] == staged for run in runs))

    def test_spot_row_shapes_and_limits_are_validated(self):
        self.seed()
        query, expected = nonempty_example()
        for row in ({"query": query, "expected": expected},
                    {"query": query, "expected_top_id": expected},
                    [query, expected]):
            report = self.catalog.preview(EDITOR, {"spot_checks": [row]})
            self.assertEqual(report["groups"]["spot"]["matched"], 1)
        with self.assertRaises(BusinessError):
            self.catalog.preview(EDITOR, {"spot_checks": []})
        with self.assertRaises(BusinessError):
            self.catalog.preview(EDITOR, {"spot_checks": [object()]})
        with self.assertRaises(BusinessError):
            self.catalog.preview(EDITOR, {"spot_checks": [["only-query"]]})
        with self.assertRaises(BusinessError):
            self.catalog.preview(EDITOR, {"spot_checks": [[query, expected]] * 2001})

    def test_viewer_cannot_read_check_runs(self):
        self.seed()
        with self.assertRaises(Forbidden):
            self.catalog.check_runs(VIEWER)


class DutyConcurrencyTests(CatalogCase):
    def test_concurrent_check_publishes_only_one_takes_effect(self):
        generation = self.seed()
        revision_a = self.edit("stage", {"policy": {**POLICY, "concurrency": "a"}}, "duty-conc-a")["revision"]
        revision_b = self.edit("stage", {"policy": {**POLICY, "concurrency": "b"}}, "duty-conc-b")["revision"]
        spot = [[DEMOS[i % len(DEMOS)][0], DEMOS[i % len(DEMOS)][1]] for i in range(2000)]
        gate = Barrier(2)

        def publish(revision, key):
            gate.wait(timeout=5)
            try:
                result = self.edit("publish",
                                   {"revision": revision, "expected_generation": generation,
                                    "spot_checks": spot, "require_match": True}, key)
                return "won", result["generation"]
            except Conflict:
                return "conflict", None

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda args: publish(*args),
                                     [(revision_a, "duty-pub-a"), (revision_b, "duty-pub-b")]))
        self.assertEqual([kind for kind, _ in outcomes].count("won"), 1, outcomes)
        self.assertEqual([kind for kind, _ in outcomes].count("conflict"), 1, outcomes)
        self.assertEqual(self.catalog.status()["generation"], generation + 1)
        live = self.catalog.search(PUBLISHER, DEMOS[0][0])
        self.assertEqual(live["generation"], generation + 1)
        self.assertEqual(live["items"][0]["id"], "RF-TIDE")


class DutyHttpTests(CatalogCase):
    def setUp(self):
        super().setUp()
        tokens = {VIEW_TOKEN: VIEWER,
                  EDIT_TOKEN: Actor("http-duty-editor", "editor"),
                  PUBLISH_TOKEN: Actor("http-duty-publisher", "publisher")}
        self.server = create_server(("127.0.0.1", 0), self.catalog, tokens)
        self.thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)
        self.generation = self.seed()

    def close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)

    def request(self, verb, path, token=None, body=None, key=None):
        headers = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if body is not None:
            headers["Content-Type"] = "application/json"
        if key:
            headers["Idempotency-Key"] = key
        client = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            client.request(verb, path, json.dumps(body) if body is not None else None, headers)
            response = client.getresponse()
            return response.status, json.loads(response.read())
        finally:
            client.close()

    def test_check_endpoint_reports_groups_and_failed_publish_retains_report(self):
        spot = [[DEMOS[0][0], "RF-TIDE"], [DEMOS[1][0], "RF-GUEST"]]
        status, report = self.request("POST", "/v1/check", EDIT_TOKEN, {"spot_checks": spot})
        self.assertEqual(status, 200)
        self.assertEqual(report["groups"]["fixed"]["total"], len(DEMOS))
        self.assertEqual(report["groups"]["spot"]["unique"], 2)
        self.assertIn("本周抽查", report["summary"])

        status, _ = self.request("GET", "/v1/checks")
        self.assertEqual(status, 401)
        status, runs = self.request("GET", "/v1/checks", PUBLISH_TOKEN)
        self.assertEqual(status, 200)
        self.assertTrue(any(run["kind"] == "preview" for run in runs["runs"]))

        status, staged = self.request("POST", "/v1/stage", EDIT_TOKEN,
                                      {"policy": DUTY_BAD_POLICY}, key="http-duty-stage")
        self.assertEqual(status, 200, staged)
        status, error = self.request("POST", "/v1/publish", PUBLISH_TOKEN,
                                      {"revision": staged["revision"],
                                       "expected_generation": self.generation,
                                       "spot_checks": cherry_passing_spot()},
                                      key="http-duty-blocked")
        self.assertEqual(status, 409)
        self.assertIn("固定样例", error["message"])
        details = error["details"]
        self.assertEqual(details["reason"], "fixed_samples_failed")
        self.assertFalse(details["report"]["groups"]["fixed"]["passed"])

        status, releases = self.request("GET", "/v1/releases", PUBLISH_TOKEN)
        self.assertEqual(status, 200)
        self.assertEqual(releases["current"]["generation"], self.generation)

        status, runs = self.request("GET", "/v1/checks", PUBLISH_TOKEN)
        self.assertEqual(status, 200)
        retained = [run for run in runs["runs"]
                    if run["kind"] == "publish" and not run["passed"]]
        self.assertTrue(retained)
        self.assertEqual(retained[0]["fixed_matched"], 3)


class DutyCliTests(CatalogCase):
    def run_cli(self, *args, input_json=None):
        return subprocess.run([sys.executable, "-m", "app", "--db", str(self.database), *args],
                             input=json.dumps(input_json) if input_json is not None else None,
                             capture_output=True, text=True, timeout=15)

    def test_cli_check_file_dedups_2000_rows(self):
        self.seed()
        spot_file = self.database.parent / "duty-spot-2000.json"
        query, expected = nonempty_example()
        spot_file.write_text(json.dumps({"spot_checks": [[query, expected]] * 2000}), encoding="utf-8")
        started = time.perf_counter()
        result = self.run_cli("check", str(spot_file))
        elapsed = time.perf_counter() - started
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLess(elapsed, 10.0, f"2000-row CLI check took {elapsed:.2f}s")
        # The fresh CLI process (interpreter + SQLite + 2000-row report) stays
        # well under the 128 MiB peak-memory duty budget (ru_maxrss is KiB).
        child_peak_kib = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
        self.assertLess(child_peak_kib, 128 * 1024, f"child peak RSS {child_peak_kib} KiB")
        report = json.loads(result.stdout)
        spot = report["groups"]["spot"]
        self.assertEqual((spot["rows"], spot["unique"], spot["duplicates"]), (2000, 1, 1999))
        self.assertEqual(spot["ratio"], 1.0)
        self.assertEqual(report["groups"]["fixed"]["matched"], len(DEMOS))
        self.assertIn("本周抽查", report["summary"])

    def test_cli_failed_publish_keeps_old_generation_and_reports_check(self):
        generation = self.seed()
        bad_revision = self.edit("stage", {"policy": DUTY_BAD_POLICY}, "cli-duty-bad")["revision"]
        body_file = self.database.parent / "duty-publish-bad.json"
        body_file.write_text(json.dumps({
            "revision": bad_revision,
            "expected_generation": generation,
            "spot_checks": cherry_passing_spot(),
        }), encoding="utf-8")
        result = self.run_cli("--role", "publisher", "--actor", "cli-duty-publisher",
                              "publish", str(body_file), "--key", "cli-duty-blocked")
        self.assertEqual(result.returncode, 2)
        error = json.loads(result.stderr)
        self.assertEqual(error["error"], "conflict")
        self.assertIn("固定样例", error["message"])
        self.assertEqual(error["details"]["reason"], "fixed_samples_failed")
        self.assertEqual(self.catalog.status()["generation"], generation)
        runs = self.catalog.check_runs(PUBLISHER)["runs"]
        self.assertTrue(any(run["kind"] == "publish" and not run["passed"] for run in runs))
