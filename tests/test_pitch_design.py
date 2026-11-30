"""Offline geometry, native-chart and data-propagation coverage."""
import copy
import importlib.util
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET
import zipfile

from pptx import Presentation
from pptx.enum.chart import XL_CHART_TYPE

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("pitch_design", ROOT / "tools/build_pitch.py")
pitch = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pitch)


def metric(amount):
    return {"value": amount, "basis": "isolated offline fixture", "reason": None}


def fixture():
    """Do not depend on generated report files or fresh account observations."""
    rows = []
    for variant, sharpe in (("overnight 1.3x / intraday 0.4x + skip", 1.18),
                            ("buy&hold 1.0x", .91), ("max leverage 2.0x all day", .84)):
        rows.append(dict(period="2010+", variant=variant, annual_return_pct=metric(18.5),
                         volatility_pct=metric(15.7), sharpe=metric(sharpe)))
    observations = [dict(timestamp_et=f"2026-11-20T{hour:02d}:00:05-05:00", equity_usd=metric(amount),
                         source_path=f"logs/cycles/{hour}.json", kind="execution_after" if hour in (11, 15) else "audit")
                    for hour, amount in ((11, 99980), (12, 100014), (13, 99700), (14, 99600), (15, 99550), (16, 99539))]
    cycles = [dict(started_et=f"2026-11-20T{hour:02d}:00:05-05:00", run_type="risk_check", outcome="HOLD", seconds=14)
              for hour in range(12, 16)]
    cycles += [dict(started_et="2026-11-20T15:40:05-05:00", run_type="evening_build", outcome="EXECUTED", seconds=84.3),
               dict(started_et="2026-11-20T16:15:05-05:00", run_type="daily_report", outcome="REPORTED", seconds=19.8)]
    return dict(metrics={"return_vs_reference_pct": metric(-.461347), "latest_equity_usd": metric(99538.653),
                         "reference_equity_usd": metric(100000), "production_fee_estimate_usd": metric(1.98),
                         "sampled_max_drawdown_pct": metric(-.46)},
                attribution={"positions": [dict(symbol="QQQ", marked_pnl_estimate_usd=metric(-695.144)),
                                           dict(symbol="TQQQ", marked_pnl_estimate_usd=metric(232.64))],
                             "net_marked_pnl_estimate_usd": metric(-458.454), "equity_reconciliation_residual_usd": metric(6.03)},
                limits_snapshot={"risk": {"derisk_equity_usd": 95000, "kill_equity_usd": 92000},
                                 "core": {"overnight_target_exposure": 1.3, "intraday_target_exposure": .4},
                                 "competition_rules": {"fees": {"stock_platform_fee_per_order_usd": .99}},
                                 "self_limits": {"max_single_ticker_buy_usd": 39000}},
                backtest={"rows": rows}, equity_observations=observations, cycles=cycles,
                orders=[dict(symbol=symbol, side="BUY", filled_qty=metric(qty), fill_price=metric(price),
                             fill_valid=True, source_paths=[f"logs/cycles/{hour}.json"])
                        for symbol, qty, price, hour in (("QQQ", 62, 623.712, 11), ("TQQQ", 727, 41.13, 15))],
                qoder_usage={"test_count": 301, "deployed_agents": 4, "active_trading_agents": 3, "refusals": 3,
                             "defects_found": 18, "groups": [{"heading": "Desktop", "text": "Evidence",
                                                              "citations": [{"source_path": "handoff/reports/016.md"}]}],
                             "framing": "One owner directing Qoder."})


class PitchDesignTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = fixture()
        cls.slides = pitch.pitch_slides(cls.data)
        cls.layouts = [pitch.slide_layout(item, i) for i, item in enumerate(cls.slides, 1)]
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.out = Path(temp.name)
        with patch("socket.socket.connect", side_effect=AssertionError("Network forbidden")):
            pitch.build(cls.slides, cls.out)
        cls.deck = Presentation(cls.out / "overnight-tilt-draft.pptx")
        cls.preview = (cls.out / "pitch-preview.html").read_text()

    def test_canvas_and_all_primitive_bounds_respect_safe_margins(self):
        self.assertAlmostEqual(13.333, self.deck.slide_width / 914400, places=5)
        self.assertAlmostEqual(7.5, self.deck.slide_height / 914400, places=5)
        for index, layout in enumerate(self.layouts, 1):
            for node in layout["nodes"]:
                with self.subTest(slide=index, node=node["name"]):
                    xs, ys = (node["x"], node["x"]+node["w"]), (node["y"], node["y"]+node["h"])
                    self.assertGreaterEqual(min(xs), .7-1e-6)
                    self.assertGreaterEqual(min(ys), .7-1e-6)
                    self.assertLessEqual(max(xs), 13.333-.7+1e-6)
                    self.assertLessEqual(max(ys), 7.5-.7+1e-6)

    def test_saved_shape_bounds_respect_safe_margins(self):
        for index, slide in enumerate(self.deck.slides, 1):
            for shape in slide.shapes:
                with self.subTest(slide=index, shape=shape.name):
                    self.assertGreaterEqual(shape.left / 914400, .7-1e-5)
                    self.assertGreaterEqual(shape.top / 914400, .7-1e-5)
                    self.assertLessEqual((shape.left+shape.width) / 914400, 13.333-.7+1e-5)
                    self.assertLessEqual((shape.top+shape.height) / 914400, 7.5-.7+1e-5)

    def test_text_uses_arial_at_least_twelve_points(self):
        for slide in self.deck.slides:
            for shape in slide.shapes:
                if shape.has_text_frame:
                    for paragraph in shape.text_frame.paragraphs:
                        self.assertEqual("Arial", paragraph.font.name)
                        self.assertGreaterEqual(paragraph.font.size.pt, 12)
                if shape.has_chart:
                    self.assertEqual("Arial", shape.chart.font.name)
                    for axis in (shape.chart.category_axis, shape.chart.value_axis):
                        self.assertEqual("Arial", axis.tick_labels.font.name)
                        self.assertGreaterEqual(axis.tick_labels.font.size.pt, 12)

    def test_text_fits_without_minifont_or_title_overflow(self):
        for index, layout in enumerate(self.layouts, 1):
            for node in layout["nodes"]:
                if node["type"] != "text":
                    continue
                lines = node["text"].split("\n")
                with self.subTest(slide=index, node=node["name"]):
                    self.assertGreaterEqual(node["size"], 12)
                    self.assertLessEqual(node["size"]/72*(.95+(len(lines)-1)*1.08), node["h"]+.025)
                    for line in lines:
                        self.assertLessEqual(pitch._line_width(line, node["size"], node["bold"]), node["w"]+.025)
                    if node["name"] == "slide-title":
                        self.assertEqual(32, node["size"])
                        self.assertLessEqual(len(lines), 2)

    def test_text_boxes_do_not_overlap_each_other(self):
        for index, layout in enumerate(self.layouts, 1):
            texts = [n for n in layout["nodes"] if n["type"] == "text"]
            for i, left in enumerate(texts):
                for right in texts[i+1:]:
                    overlap_x = min(left["x"]+left["w"], right["x"]+right["w"])-max(left["x"], right["x"])
                    overlap_y = min(left["y"]+left["h"], right["y"]+right["h"])-max(left["y"], right["y"])
                    self.assertFalse(overlap_x > .005 and overlap_y > .005,
                                     f"slide {index}: {left['name']} overlaps {right['name']}")

    def test_exactly_two_dark_slides_and_consistent_furniture(self):
        self.assertEqual([1, 12], [i for i, x in enumerate(self.layouts, 1) if x["background"] == pitch.INK])
        for index, (slide, layout) in enumerate(zip(self.deck.slides, self.layouts), 1):
            self.assertEqual(layout["background"], str(slide.background.fill.fore_color.rgb))
            names = [n["name"] for n in layout["nodes"]]
            for expected in ("section-tag", "source-footer", "page-footer"):
                self.assertIn(expected, names)
            if index not in (1, 12):
                self.assertIn("title-rule", names)
            self.assertEqual(f"{index} / 12", next(n["text"] for n in layout["nodes"] if n["name"] == "page-footer"))

    def test_title_rules_clear_two_line_title_boxes(self):
        for layout in self.layouts[1:11]:
            title = next(n for n in layout["nodes"] if n["name"] == "slide-title")
            rule = next(n for n in layout["nodes"] if n["name"] == "title-rule")
            self.assertGreaterEqual(rule["y"] - title["y"] - title["h"], .12)

    def test_text_contrast_on_its_actual_background(self):
        def luminance(color):
            channels = [int(color[i:i+2], 16)/255 for i in (0, 2, 4)]
            linear = [c/12.92 if c <= .04045 else ((c+.055)/1.055)**2.4 for c in channels]
            return sum(c*w for c, w in zip(linear, (.2126, .7152, .0722)))
        for index, layout in enumerate(self.layouts, 1):
            painted = []
            for node in layout["nodes"]:
                if node["type"] == "rect":
                    painted.append(node)
                if node["type"] != "text":
                    continue
                background = layout["background"]
                for shape in painted:
                    if (shape["x"] <= node["x"] and shape["y"] <= node["y"]
                            and shape["x"]+shape["w"] >= node["x"]+node["w"]-1e-6
                            and shape["y"]+shape["h"] >= node["y"]+node["h"]-1e-6):
                        background = shape["fill"]
                levels = sorted((luminance(node["color"]), luminance(background)))
                contrast = (levels[1]+.05)/(levels[0]+.05)
                minimum = 3 if node["size"] >= 18 or node["bold"] and node["size"] >= 14 else 4.4
                self.assertGreaterEqual(contrast, minimum, f"slide {index}: {node['name']}")

    def test_native_horizontal_sharpe_and_dollar_equity_charts(self):
        charts = [(i, shape.chart) for i, slide in enumerate(self.deck.slides, 1) for shape in slide.shapes if shape.has_chart]
        self.assertEqual([2, 7], [i for i, _ in charts])
        self.assertEqual(XL_CHART_TYPE.BAR_CLUSTERED, charts[0][1].chart_type)
        self.assertEqual((1.18, .91, .84), charts[0][1].series[0].values)
        self.assertTrue(charts[0][1].plots[0].has_data_labels)
        self.assertEqual(XL_CHART_TYPE.LINE, charts[1][1].chart_type)
        self.assertEqual('$#,##0', charts[1][1].value_axis.tick_labels.number_format)
        for _, chart in charts:
            ns = {"c": "http://schemas.openxmlformats.org/drawingml/2006/chart"}
            self.assertIsNotNone(chart._chartSpace.find(".//c:plotArea/c:layout/c:manualLayout", ns))
        self.assertFalse(any(shape.has_table for slide in self.deck.slides for shape in slide.shapes))

    def test_twelve_slides_and_notes_total_three_hundred_seconds(self):
        self.assertEqual(12, len(self.deck.slides))
        self.assertEqual(300, sum(int(re.match(r"(\d+) seconds\.", s["notes"]).group(1)) for s in self.slides))
        for slide, item in zip(self.deck.slides, self.slides):
            self.assertIn(item["notes"], slide.notes_slide.notes_text_frame.text)
        self.assertEqual(pitch.SAMPLE, self.slides[-1]["paragraph"])
        self.assertEqual(1, self.preview.count("Four overnight holds cannot confirm or refute"))

    def test_architecture_roles_permissions_verifier_and_dashed_watch(self):
        nodes = self.layouts[4]["nodes"]
        self.assertEqual(3, sum(n["name"].startswith("role-") and n["name"] != "role-band" for n in nodes))
        self.assertEqual(3, sum(n["name"] == "permission-badge" for n in nodes))
        self.assertEqual(2, sum(n["type"] == "arrow" for n in nodes))
        watch = next(n for n in nodes if n["name"] == "read-only-watch")
        self.assertTrue(watch["dashed"])
        for wording in ("recomputes exposure", "recomputes targets", "Mismatch → no trade", "Never trades"):
            self.assertIn(wording, " ".join(n.get("text", "") for n in nodes))

    def test_rejection_tiles_paired_failure_rows_and_contribution_cards(self):
        self.assertEqual(6, sum(n["name"] == "rejection-tile" for n in self.layouts[3]["nodes"]))
        self.assertEqual(12, sum(n["name"] == "amber-cross" for n in self.layouts[3]["nodes"]))
        for layout in self.layouts[7:9]:
            self.assertEqual(4, sum(n["name"] == "failure-change-arrow" for n in layout["nodes"]))
            self.assertEqual(4, sum(n["type"] == "rect" and n["name"].startswith("failure-") for n in layout["nodes"]))
            self.assertEqual(4, sum(n["type"] == "rect" and n["name"].startswith("change-") for n in layout["nodes"]))
        self.assertEqual([(n["x"], n["y"], n["w"], n["h"]) for n in self.layouts[7]["nodes"]],
                         [(n["x"], n["y"], n["w"], n["h"]) for n in self.layouts[8]["nodes"]])
        self.assertEqual(4, sum(n["name"] == "qoder-contribution" for n in self.layouts[9]["nodes"]))

    def test_filled_buy_annotations_and_scheduled_facts_are_evidence_based(self):
        item = self.slides[6]
        self.assertEqual("62 QQQ @ $623.71 · 727 TQQQ @ $41.13", item["fill_text"])
        self.assertEqual([0, 4], [a["point_index"] for a in item["annotations"]])
        self.assertEqual(2, sum(n["name"] == "filled-buy-marker" for n in self.layouts[6]["nodes"]))
        self.assertEqual([( "6", "scheduled runs"), ("0", "failures"), ("under 90s", "cycles")], item["scheduled_facts"])
        changed = fixture()
        changed["cycles"][0]["outcome"] = "NO_TRADE"
        changed["cycles"][1]["seconds"] = 140
        changed["orders"][0]["fill_valid"] = False
        item = pitch.pitch_slides(changed)[6]
        self.assertEqual("727 TQQQ @ $41.13", item["fill_text"])
        self.assertEqual(("1", "failures"), item["scheduled_facts"][1])
        self.assertEqual(("140s max", "cycles"), item["scheduled_facts"][2])

    def test_result_backtest_fee_limits_and_count_changes_propagate(self):
        changed = fixture()
        changed["metrics"]["return_vs_reference_pct"]["value"] = 1.23
        changed["metrics"]["latest_equity_usd"]["value"] = 101230
        changed["attribution"]["positions"][0]["marked_pnl_estimate_usd"]["value"] = -123
        changed["attribution"]["net_marked_pnl_estimate_usd"]["value"] = 246
        changed["metrics"]["production_fee_estimate_usd"]["value"] = 5
        changed["backtest"]["rows"][0]["sharpe"]["value"] = 1.42
        changed["limits_snapshot"]["self_limits"]["max_single_ticker_buy_usd"] = 38000
        changed["limits_snapshot"]["competition_rules"]["fees"]["stock_platform_fee_per_order_usd"] = 1.49
        changed["qoder_usage"]["test_count"] = 333
        changed["qoder_usage"]["defects_found"] = 19
        slides = pitch.pitch_slides(changed)
        rendered = '\n'.join(pitch.svg_layout(pitch.slide_layout(item, i)) for i, item in enumerate(slides, 1))
        for expected in ("+1.23%", "$101,230", "−$123", "$246", "−$5", "1.42", "$38,000", "$1.49", "333", "19 regression defects"):
            self.assertIn(expected, rendered)
        self.assertNotIn("247", rendered)
        self.assertIn("19", slides[7]["body"][-1])

    def test_risk_ladder_marker_moves_and_close_caption_tracks_triggers(self):
        positions = []
        for equity, caption in ((94000, "reduce-risk"), (92000, "sell-all"), (101000, "untouched")):
            changed = fixture()
            changed["metrics"]["latest_equity_usd"]["value"] = equity
            slides = pitch.pitch_slides(changed)
            self.assertIn(caption, slides[-1]["risk_caption"])
            layout = pitch.slide_layout(slides[5], 6)
            positions.append(next(n["x"] for n in layout["nodes"] if n["name"] == "current-equity-marker"))
        self.assertLess(positions[1], positions[0])
        self.assertLess(positions[0], positions[2])

    def test_missing_values_do_not_invent_counts_fills_or_account_results(self):
        changed = fixture()
        changed.pop("qoder_usage")
        changed["equity_observations"] = []
        changed["orders"] = []
        changed["cycles"] = []
        for key in ("latest_equity_usd", "return_vs_reference_pct", "reference_equity_usd", "production_fee_estimate_usd"):
            changed["metrics"][key]["value"] = None
        changed["attribution"]["positions"] = []
        changed["backtest"]["rows"][0]["sharpe"]["value"] = None
        slides = pitch.pitch_slides(changed)
        rendered = '\n'.join(pitch.svg_layout(pitch.slide_layout(item, i)) for i, item in enumerate(slides, 1))
        self.assertIn("No account results yet", rendered)
        self.assertIn("No filled orders recorded", rendered)
        self.assertIn("Not enough account readings", rendered)
        self.assertIn("Backtest values not available", rendered)
        self.assertNotIn("247", rendered)
        self.assertNotRegex(rendered, r">301</tspan>")
        self.assertNotIn("both loss triggers untouched", rendered)
        self.assertEqual(4, rendered.count('data-name="contribution-number"'))
        self.assertNotIn("current-equity-marker", rendered)

    def test_html_uses_same_geometry_and_has_no_external_assets(self):
        self.assertEqual(12, self.preview.count('<section id="slide-'))
        self.assertEqual(12, self.preview.count('viewBox="0 0 1279.968 720"'))
        for layout in self.layouts:
            self.assertIn(pitch.svg_layout(layout), self.preview)
        self.assertNotRegex(self.preview, r'<(?:script|link|img)[^>]+(?:src|href)=|https?://(?!www\.w3\.org)|@import|url\(')
        self.assertNotIn("foreignObject", self.preview)
        self.assertIn("body.review", self.preview)

    def test_json_metadata_roundtrips_and_full_citations_remain(self):
        saved = json.loads((self.out / "pitch-content.json").read_text())
        self.assertEqual(json.loads(json.dumps(self.slides)), saved)
        self.assertEqual(self.data["qoder_usage"]["groups"], saved[9]["qoder_usage"]["groups"])
        self.assertIn("handoff/reports/016.md", json.dumps(saved[9]))
        self.assertIn("tools/run_cycle.py", saved[4]["source"])
        self.assertEqual(self.slides[1]["table"], saved[1]["table"])
        self.assertEqual(self.slides[6]["fill_text"], saved[6]["fill_text"])
        self.assertEqual(self.slides[6]["points"], [tuple(p) for p in saved[6]["points"]])

    def test_builder_attribution_is_explicit_without_model_hierarchy(self):
        content = self.slides[9]
        self.assertIn("Qoder wrote its tests", content["body"][2])
        self.assertIn("Qoder wrote its tests", content["body"][2])
        self.assertIn("TASK019", content["body"][2])
        self.assertIn("reviewed every report", content["body"][1])
        all_text = json.dumps(self.slides)
        self.assertNotRegex(all_text, r"planner-fixed|planner commit|human/planner")
        self.assertIn("limits file", all_text)
        self.assertIn("reusable Skill", all_text)

    def test_native_chart_package_has_explicit_legible_font_sizes(self):
        ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
        with zipfile.ZipFile(self.out / "overnight-tilt-draft.pptx") as archive:
            for name in archive.namelist():
                if not re.match(r"ppt/charts/chart\d+\.xml$", name):
                    continue
                root = ET.fromstring(archive.read(name))
                for element in root.findall(".//a:defRPr", ns):
                    if element.get("sz") is not None:
                        self.assertGreaterEqual(int(element.get("sz")), 1200)
                for element in root.findall(".//a:latin", ns):
                    self.assertEqual("Arial", element.get("typeface"))


if __name__ == "__main__":
    unittest.main()
