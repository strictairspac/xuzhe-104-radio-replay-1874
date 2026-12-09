from unittest import TestCase

from app.domain.contracts import POLICY, QUERY, RECORDS
from app.domain.engine import evaluate
from app.domain.workflow import apply


class ReplayTests(TestCase):
    def lineup(self, changes=None, rows=RECORDS, policy=POLICY):
        return evaluate({**QUERY, **(changes or {})}, rows, policy, {})

    def test_urgent_topic_reserves_earlier_minute(self):
        result = self.lineup()
        self.assertEqual([item["id"] for item in result["items"]], ["RF-TIDE", "RF-NIGHT"])
        self.assertEqual(result["unfilled"], 1)

    def test_series_limit_excludes_two_clear_entries_for_same_series(self):
        pool = RECORDS[:2]
        self.assertEqual(len(self.lineup(rows=pool)["items"]), 1)
        self.assertEqual(len(self.lineup(rows=pool, policy={**POLICY, "max_per_series": 2})["items"]), 2)

    def test_license_covers_entire_program_at_inclusive_end(self):
        self.assertEqual(self.lineup({"air_minute": 133}, rows=RECORDS[:1])["items"][0]["ends"], 142)
        self.assertEqual(self.lineup({"air_minute": 134}, rows=RECORDS[:1])["items"], [])

    def test_wrong_rights_never_enter_pool(self):
        result = self.lineup({"region": "hill"})
        self.assertEqual(result["excluded"]["no_territorial_rights"], 3)

    def test_schedule_optimizes_two_short_programs_over_one_favorite(self):
        result = self.lineup({"minutes": 13})
        ids = [item["id"] for item in result["items"]]
        self.assertEqual(ids, ["RF-CANAL", "RF-TRAIN"])

    def test_malformed_schedule_input_does_not_lie_about_routes(self):
        self.assertEqual(self.lineup(rows=[{**RECORDS[0], "minutes": True}])["excluded"], {"input_quarantine": 1})
        with self.assertRaises(ValueError):
            self.lineup({"topics": "harbor"})

    def test_paused_item_keeps_receipt_and_reflows_slate(self):
        payload = {"id": "RF-TIDE", "receipt": "LIC-780", "version": 1, "note": "许可复核暂挂"}
        change = apply("pause_playout", payload, RECORDS, POLICY, {})
        result = self.lineup(rows=[*change["changes"], *RECORDS[1:]])
        self.assertEqual(change["response"]["receipt"], "LIC-780")
        self.assertEqual(result["items"][0]["id"], "RF-CANAL")

    def test_version_fence_blocks_old_monitor_event(self):
        with self.assertRaises(ValueError):
            apply("pause_playout", {"id": "RF-TIDE", "receipt": "LIC-780", "version": 0, "note": "旧巡检事件"}, RECORDS, POLICY, {})
