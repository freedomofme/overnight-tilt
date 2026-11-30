"""Dependency-free preview coverage; native PPTX validation remains separate."""
import copy
import json
from pathlib import Path
import re
import sys
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tools import build_pitch as pitch


def metric(value):
    return {"value": value, "basis": "isolated fixture", "reason": None}


def fixture():
    observations = [{"timestamp_et": f"2026-11-{day}T10:00:00-05:00", "equity_usd": metric(equity),
                     "source_path": f"logs/cycles/{day}.json", "kind": "audit"}
                    for day, equity in ((20, 99539), (23, 107127), (24, 104683), (25, 99803))]
    return {
        "metrics": {"return_vs_reference_pct": metric(-.196914), "latest_equity_usd": metric(99803.086),
                    "reference_equity_usd": metric(100000), "production_fee_estimate_usd": metric(11.261),
                    "sampled_max_drawdown_pct": metric(-7.78)},
        "attribution": {"positions": [], "net_marked_pnl_estimate_usd": metric(-194.021),
                        "equity_reconciliation_residual_usd": metric(0)},
        "limits_snapshot": {"risk": {"derisk_equity_usd": 95000, "kill_equity_usd": 92000},
                            "core": {"overnight_target_exposure": 1.3, "intraday_target_exposure": .4},
                            "competition_rules": {"fees": {"stock_platform_fee_per_order_usd": .99}},
                            "self_limits": {"max_single_ticker_buy_usd": 39000}},
        "backtest": {"rows": [{"period": "2010+", "variant": variant,
                               "annual_return_pct": metric(18), "volatility_pct": metric(16),
                               "sharpe": metric(sharpe)} for variant, sharpe in (
                                   ("overnight 1.3x / intraday 0.4x + skip", 1.18),
                                   ("buy&hold 1.0x", .91), ("max leverage 2.0x all day", .84))]},
        "equity_observations": observations, "latest_observation": observations[-1],
        "cycles": [{"started_et": "2026-11-25T10:00:02-05:00", "run_type": "risk_check",
                    "outcome": "HOLD", "seconds": 17}], "orders": [],
        "qoder_usage": {"test_count": 350, "deployed_agents": 4, "active_trading_agents": 3,
                        "refusals": 3, "defects_found": 18, "groups": []},
        "operations": {"dates": [{"date": "2026-11-25", "coverage": {"status": "PARTIAL"},
                                  "attribution": {"overnight_usd": metric(-5357.89),
                                                  "intraday_usd": metric(None),
                                                  "partial_intraday_usd": metric(477.855),
                                                  "endpoints": {
                                                      "previous_daily_report": {"equity": metric(104683.121)},
                                                      "latest_hold": {"equity": metric(99803.086)}}},
                                  "fees": {"total_estimate_usd": metric(2.097)}}],
                       "shortfall_summary": {"roundtrip": {"weighted_bp": metric(66.4494)}}},
    }


class PitchPreviewTests(unittest.TestCase):
    def setUp(self):
        self.data = fixture()
        self.slides = pitch.pitch_slides(self.data)
        self.layouts = [pitch.slide_layout(item, index) for index, item in enumerate(self.slides, 1)]

    def test_twelve_slides_and_three_hundred_seconds(self):
        self.assertEqual(12, len(self.slides))
        self.assertEqual(300, sum(int(re.match(r"(\d+) seconds", s["notes"]).group(1)) for s in self.slides))
        self.assertEqual(pitch.SAMPLE, self.slides[-1]["paragraph"])

    def test_latest_date_and_partial_legs_replace_first_day_claim(self):
        slide = self.slides[10]
        self.assertEqual([("Overnight", -5357.89), ("Intraday · partial", 477.855), ("Fees", -2.097)],
                         slide["attribution_tiles"])
        self.assertAlmostEqual(-4880.035, slide["net"])
        self.assertIn("2026-11-25", slide["source"])
        self.assertIn("already included", slide["net_caption"])
        self.assertNotIn("QQQ drove the first day", slide["title"])

    def test_completed_day_uses_evening_leg_and_daily_report(self):
        data = copy.deepcopy(self.data)
        day = data["operations"]["dates"][0]
        day["coverage"]["status"] = "COMPLETE_RECORDED_SESSION"
        day["attribution"]["intraday_usd"]["value"] = 100
        day["attribution"]["endpoints"]["daily_report"] = {"equity": metric(99900)}
        slide = pitch.pitch_slides(data)[10]
        self.assertEqual(("Intraday", 100), slide["attribution_tiles"][1])
        self.assertAlmostEqual(99900 - 104683.121, slide["net"])
        self.assertNotIn("session is partial", slide["title"])

    def test_missing_leg_and_cost_do_not_become_zero(self):
        data = copy.deepcopy(self.data)
        day = data["operations"]["dates"][0]
        day["attribution"]["overnight_usd"]["value"] = None
        day["attribution"]["endpoints"]["previous_daily_report"] = None
        data["operations"]["shortfall_summary"]["roundtrip"]["weighted_bp"]["value"] = None
        slide = pitch.pitch_slides(data)[10]
        self.assertIsNone(slide["attribution_tiles"][0][1])
        self.assertIsNone(slide["net"])
        self.assertIn("Not available", slide["attribution_note"])

    def test_optional_operations_preserve_legacy_snapshot(self):
        data = copy.deepcopy(self.data)
        data.pop("operations")
        data["attribution"]["positions"] = [{"symbol": "QQQ", "marked_pnl_estimate_usd": metric(-100)}]
        self.assertEqual(("QQQ", -100), pitch.pitch_slides(data)[10]["attribution_tiles"][0])

    def test_full_account_sequence_and_sparse_dates_propagate(self):
        points = self.slides[6]["points"]
        self.assertEqual(4, len(points))
        self.assertEqual(["11/20", "11/23", "11/24", "11/25 10:00"], [p[0] for p in points])
        data = copy.deepcopy(self.data)
        data["equity_observations"].insert(1, {"timestamp_et": "2026-11-20T11:00:00-05:00", "equity_usd": metric(100000)})
        self.assertEqual("", pitch.pitch_slides(data)[6]["points"][1][0])
        self.assertIn("initial build, not the only trades", self.slides[6]["notes"])

    def test_latest_return_and_risk_caption_are_not_day_one(self):
        self.assertIn("Down 0.20%", self.slides[-1]["title"])
        self.assertIn("25 Nov", self.slides[-1]["risk_caption"])
        self.assertIn("Loss triggers untouched", self.slides[-1]["title"])

    def test_preview_does_not_import_pptx_or_replace_existing_deck(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            deck = output / "overnight-tilt-draft.pptx"
            deck.write_bytes(b"historical editable deck")
            with patch.dict(sys.modules, {"pptx": None}), patch("socket.socket.connect", side_effect=AssertionError("network forbidden")):
                pitch.build_preview(self.slides, output)
                with self.assertRaises(ModuleNotFoundError):
                    pitch.build(self.slides, output)
            self.assertEqual(b"historical editable deck", deck.read_bytes())
            self.assertEqual(json.loads(json.dumps(self.slides)), json.loads((output / "pitch-content.json").read_text()))
            page = (output / "pitch-preview.html").read_text()
            self.assertEqual(12, page.count('<section id="slide-'))
            self.assertIn("editable PPTX was not rebuilt", page)
            for layout in self.layouts:
                self.assertIn(pitch.svg_layout(layout), page)

    def test_keyboard_navigation_uses_nearest_top_on_short_responsive_slides(self):
        with tempfile.TemporaryDirectory() as directory:
            pitch.build_preview(self.slides, directory)
            page = (Path(directory) / "pitch-preview.html").read_text()
        script = re.search(r"<script>(.*?)</script>", page, re.S).group(1)
        program = r'''
const vm = require('node:vm');
let listener, selected;
const sections = [-300, -5, 290, 585].map((top, index) => ({
  getBoundingClientRect: () => ({top, bottom: top + 295}),
  scrollIntoView: () => {selected = index;}
}));
const sandbox = {innerHeight: 593, document: {
  addEventListener: (name, fn) => {listener = fn;}, querySelectorAll: () => sections
}};
vm.createContext(sandbox);
vm.runInContext(process.argv[1], sandbox);
const result = ['ArrowRight','PageDown','ArrowLeft','PageUp'].map(key => {
  listener({key, preventDefault() {}}); return selected;
});
console.log(JSON.stringify(result));
'''
        result = subprocess.run(["node", "-e", program, script], capture_output=True, text=True)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual([2, 2, 0, 0], json.loads(result.stdout))

    def test_preview_has_no_external_resources(self):
        with tempfile.TemporaryDirectory() as directory:
            pitch.build_preview(self.slides, directory)
            page = (Path(directory) / "pitch-preview.html").read_text()
        self.assertNotRegex(page, r'<(?:script|link|img)[^>]+(?:src|href)=|@import|url\(')
        self.assertIn("ArrowRight", page)
        self.assertIn("PageUp", page)
        self.assertNotIn("foreignObject", page)

    def test_bounds_and_fonts_preserve_design_contract(self):
        for index, layout in enumerate(self.layouts, 1):
            for node in layout["nodes"]:
                with self.subTest(slide=index, node=node["name"]):
                    self.assertGreaterEqual(min(node["x"], node["x"] + node["w"]), .7 - 1e-6)
                    self.assertGreaterEqual(min(node["y"], node["y"] + node["h"]), .7 - 1e-6)
                    self.assertLessEqual(max(node["x"], node["x"] + node["w"]), pitch.WIDTH - .7 + 1e-6)
                    self.assertLessEqual(max(node["y"], node["y"] + node["h"]), pitch.HEIGHT - .7 + 1e-6)
                    if node["type"] == "text":
                        self.assertGreaterEqual(node["size"], 12)

    def test_text_fits_and_titles_have_at_most_two_lines(self):
        for index, layout in enumerate(self.layouts, 1):
            for node in layout["nodes"]:
                if node["type"] != "text":
                    continue
                lines = node["text"].split("\n")
                with self.subTest(slide=index, node=node["name"]):
                    self.assertLessEqual(node["size"] / 72 * (.95 + (len(lines) - 1) * 1.08), node["h"] + .025)
                    for line in lines:
                        self.assertLessEqual(pitch._line_width(line, node["size"], node["bold"]), node["w"] + .025)
                    if node["name"] == "slide-title":
                        self.assertEqual(32, node["size"])
                        self.assertLessEqual(len(lines), 2)

    def test_supported_research_replaces_only_one_failure_row_as_future_candidate(self):
        data = copy.deepcopy(self.data)
        data["volatility_research"] = {"assessment": {"supports_future_candidate": True}}
        slides = pitch.pitch_slides(data)
        self.assertEqual(("Fixed overnight exposure", "Future: volatility budget"), slides[7]["pairs"][1])
        self.assertEqual(self.slides[8], slides[8])
        self.assertIn("future candidate", slides[7]["title"])
        self.assertIn("not a live change", slides[7]["notes"])
        self.assertIn("drawdown is worse", slides[7]["notes"])
        self.assertEqual(300, sum(int(re.match(r"(\d+) seconds", s["notes"]).group(1)) for s in slides))
        layout = pitch.slide_layout(slides[7], 8)
        for node in layout["nodes"]:
            if node["type"] == "text":
                for line in node["text"].split("\n"):
                    self.assertLessEqual(pitch._line_width(line, node["size"], node["bold"]), node["w"] + .025)

    def test_unsupported_research_does_not_change_failure_slides(self):
        data = copy.deepcopy(self.data)
        data["volatility_research"] = {"assessment": {"supports_future_candidate": False}}
        slides = pitch.pitch_slides(data)
        self.assertEqual(self.slides[7:9], slides[7:9])

    def test_attribution_changes_propagate_without_double_subtracting_fees(self):
        data = copy.deepcopy(self.data)
        day = data["operations"]["dates"][0]
        day["fees"]["total_estimate_usd"]["value"] = 99
        slide = pitch.pitch_slides(data)[10]
        self.assertEqual(("Fees", -99), slide["attribution_tiles"][2])
        self.assertAlmostEqual(self.slides[10]["net"], slide["net"])
        self.assertIn("do not subtract twice", slide["notes"])


if __name__ == "__main__":
    unittest.main()
