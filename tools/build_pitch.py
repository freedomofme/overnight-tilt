#!/usr/bin/env python3
"""Offline, editable pitch deck with one geometry model for PPTX and SVG preview."""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WIDTH, HEIGHT, MARGIN, PADDING = 13.333, 7.5, .7, .25
INK, PAGE, CARD = "14213D", "F7F5EF", "FFFFFF"
TEAL, AMBER, MUTED, HAIRLINE = "1F7A7A", "E08A2B", "6B7280", "E2DED3"
FONT, TITLE_SIZE, BODY_SIZE, LABEL_SIZE, HUGE_SIZE, FOOTER_SIZE = "Arial", 32, 18, 12, 80, 12
CONTENT_WIDTH = WIDTH - 2 * MARGIN
SAMPLE = "Four overnight holds cannot confirm or refute a 6.5 bp-per-night edge. Judge this entry on its design, controls and handling of evidence."


def value(item):
    """Unwrap report metrics without turning an absent observation into zero."""
    return item.get("value") if isinstance(item, dict) else item


def money(amount):
    return "Not available" if amount is None else ("−" if amount < 0 else "") + f"${abs(amount):,.0f}"


def percent(amount):
    return "Not available" if amount is None else ("−" if amount < 0 else "+") + f"{abs(amount):.2f}%"


def decimal(amount, places=2):
    return "Not available" if amount is None else f"{amount:.{places}f}"


def _line_width(line, size, bold=False):
    # Conservative Arial advance estimates, used identically by both renderers.
    units = sum(.28 if c in " il.,:;'!|" else .85 if c in "MW@%" else
                .58 if c.isupper() or c.isdigit() else .52 for c in line)
    return units * size / 72 * (1.04 if bold else 1)


def wrapped(content, width, size, bold=False):
    lines = []
    for block in str(content).split("\n"):
        current = ""
        for word in block.split():
            candidate = (current + " " + word).strip()
            if current and _line_width(candidate, size, bold) > width:
                lines.append(current)
                current = word
            else:
                current = candidate
        lines.append(current)
    return "\n".join(lines)


def text(nodes, x, y, w, h, content, size=BODY_SIZE, color=INK, bold=False,
         name="text", align="left"):
    content = wrapped(content, w, size, bold)
    nodes.append(dict(type="text", x=x, y=y, w=w, h=h, text=content,
                      size=size, color=color, bold=bold, align=align, name=name))


def rect(nodes, x, y, w, h, fill=CARD, stroke=HAIRLINE, rounded=True,
         name="card", dashed=False):
    nodes.append(dict(type="rect", x=x, y=y, w=w, h=h, fill=fill,
                      stroke=stroke, rounded=rounded, name=name, dashed=dashed))


def line(nodes, x1, y1, x2, y2, color=HAIRLINE, name="rule", dashed=False):
    nodes.append(dict(type="line", x=x1, y=y1, w=x2-x1, h=y2-y1,
                      color=color, name=name, dashed=dashed))


def arrow(nodes, x, y, w=.28, h=.22, color=TEAL, name="handoff"):
    nodes.append(dict(type="arrow", x=x, y=y, w=w, h=h, color=color, name=name))


def card(nodes, x, y, w, h, heading, detail, accent=TEAL, name="card"):
    rect(nodes, x, y, w, h, name=name)
    text(nodes, x+PADDING, y+PADDING, w-2*PADDING, .4,
         heading, 20, accent, True, name=name+"-heading")
    text(nodes, x+PADDING, y+.85, w-2*PADDING, h-1.05,
         detail, name=name+"-detail")


def chart_node(nodes, x, y, w, h, kind, **data):
    nodes.append(dict(type="chart", x=x, y=y, w=w, h=h, kind=kind,
                      name=kind+"-chart", **data))


def plot_bounds(node):
    # Native chart's inner plot layout and the SVG share these fractions.
    fx, fy, fw, fh = (.34, .08, .60, .82) if node["kind"] == "sharpe" else (.10, .08, .85, .76)
    return node["x"]+node["w"]*fx, node["y"]+node["h"]*fy, node["w"]*fw, node["h"]*fh


def equity_range(points, reference):
    values = [p[1] for p in points] + ([] if reference is None else [reference])
    low, high = min(values), max(values)
    padding = max(100, (high-low)*.15)
    return math.floor((low-padding)/100)*100, math.ceil((high+padding)/100)*100


def architecture(nodes):
    rect(nodes, .7, 2.22, 9.3, 1.08, name="desktop-verifier")
    text(nodes, .95, 2.42, 3.05, .4, "Desktop verifier", 20, TEAL, True)
    text(nodes, 4.1, 2.42, 5.65, .35,
         "✓ recomputes exposure   ✓ recomputes targets", 14, TEAL, True)
    text(nodes, 4.1, 2.87, 5.65, .25, "Mismatch → no trade", 14, INK, True)
    roles = [("Researcher", "market data only", "Quote + daily bars;\nreports exposure.", TEAL),
             ("Risk auditor", "reads account · no orders", "Equity + holdings;\napproves targets.", INK),
             ("Executor", "paper orders", "Rechecks approval,\naccount and fills.", TEAL)]
    for i, (heading, badge, detail, accent) in enumerate(roles):
        x = .7 + 3.2*i
        rect(nodes, x, 3.88, 2.9, 2.16, name=f"role-{i+1}")
        rect(nodes, x+.02, 3.90, 2.86, .57, accent, accent, name="role-band")
        text(nodes, x+.25, 4.02, 2.4, .32, heading, 20, PAGE, True)
        text(nodes, x+.25, 4.67, 2.4, .35, badge, 12, accent, True, name="permission-badge")
        text(nodes, x+.25, 5.14, 2.4, .7, detail, 18)
    for x, label, lx, lw in ((3.61, "exposure", 2.8, 1.95), (6.81, "approved $ targets", 5.8, 2.9)):
        arrow(nodes, x, 4.88, .28, .24)
        text(nodes, lx, 3.46, lw, .25, label, 12, TEAL, True, align="center")
    rect(nodes, 10.25, 2.22, 2.383, 3.82, dashed=True, name="read-only-watch")
    text(nodes, 10.5, 2.48, 1.883, .75, "Cloud watch\nRead-only", 20, TEAL, True)
    text(nodes, 10.5, 3.51, 1.883, 2.25,
         "Risk auditor\nTwo schedules\nReads + reports\nNever trades", 18)
    text(nodes, .7, 6.15, CONTENT_WIDTH, .26,
         "Three specialist roles · desktop downtime leaves holdings exposed", 12, MUTED)


def failure_pairs(nodes, item):
    text(nodes, .95, 2.22, 5.08, .25, "WHAT BROKE", 12, INK, True)
    text(nodes, 7.18, 2.22, 5.2, .25, "WHAT WE CHANGED", 12, TEAL, True)
    for i, (failure, change) in enumerate(item["pairs"]):
        y = 2.64 + i*.91
        for x, content, accent, side in ((.7, failure, AMBER, "failure"), (6.93, change, TEAL, "change")):
            rect(nodes, x, y, 5.7, .77, name=f"{side}-{i}")
            rect(nodes, x+.08, y+.2, .04, .37, accent, accent, False, name="accent")
            text(nodes, x+.25, y+.2, 5.2, .5, content, 18, INK if side == "failure" else TEAL,
                 name=f"{side}-{i}-text")
        arrow(nodes, 6.53, y+.28, .25, .2, name="failure-change-arrow")


def risk_ladder(nodes, item):
    x, w, low, high = .95, 11.433, 90000, 101000
    scale = lambda v: x + w*(max(low, min(high, v))-low)/(high-low)
    rect(nodes, .7, 2.22, CONTENT_WIDTH, 2.12, name="equity-ladder")
    equity = item["equity"]
    text(nodes, .95, 2.48, 11.0, .4,
         "Current equity · " + money(equity), 20, TEAL, True, name="current-equity")
    zones = [(low, item["kill"], INK, "Flat"),
             (item["kill"], item["derisk"], AMBER, "Halved"),
             (item["derisk"], high, TEAL, "Normal")]
    for start, end, accent, label in zones:
        left, right = scale(start), scale(end)
        if right > left:
            rect(nodes, left, 3.19, right-left, .32, accent, accent, False, name="risk-zone")
            text(nodes, left, 3.66, right-left, .28, label, 14, INK if accent == AMBER else accent, True, align="center")
    for level in (low, item["kill"], item["derisk"], high):
        marker = scale(level)
        line(nodes, marker, 3.14, marker, 3.57, INK, "threshold")
        text(nodes, max(x, min(x+w-1.25, marker-.625)), 4.0, 1.25, .23,
             money(level), 12, MUTED, align="center")
    if equity is not None:
        marker = scale(equity)
        line(nodes, marker, 2.97, marker, 3.58, INK, "current-equity-marker")
        nodes.append(dict(type="dot", x=marker-.055, y=2.94, w=.11, h=.11,
                          color=INK, name="current-equity-dot"))
    for i, (heading, detail) in enumerate([
            (money(item["cap"]), "Per-ticker buy cap"),
            ("Cash only", "No borrowing, shorts\nor options"),
            ("Fresh account", "Identity, equity + holdings\nread on every audit")]):
        card(nodes, .7+i*4.05, 4.63, 3.833, 1.71, heading, detail, name=f"risk-card-{i}")


def live_day(nodes, item):
    rect(nodes, .7, 2.22, CONTENT_WIDTH, 3.30, name="equity-card")
    points, reference = item["points"], item["reference"]
    if len(points) < 2:
        text(nodes, .95, 3.37, 11.43, .5, "Not enough account readings for a chart.", 20, MUTED)
        text(nodes, .95, 2.48, 11.43, .45, item["fill_text"], 18)
    else:
        chart_node(nodes, .95, 2.87, 11.433, 2.53, "equity", points=points, reference=reference)
        node = nodes[-1]
        px, py, pw, ph = plot_bounds(node)
        low, high = equity_range(points, reference)
        for i, annotation in enumerate(item.get("annotations", [])[:2]):
            index = annotation.get("point_index")
            label_x = 1.7 if i == 0 else 8.15
            text(nodes, label_x, 2.48, 3.95, .29, annotation["text"], 14, TEAL, True, name="buy-annotation")
            if index is not None:
                cx = px + pw*index/(len(points)-1)
                cy = py + ph*(high-points[index][1])/(high-low)
                line(nodes, cx, 2.84, cx, cy, TEAL, "buy-leader", dashed=True)
                nodes.append(dict(type="dot", x=cx-.055, y=cy-.055, w=.11, h=.11,
                                  color=TEAL, name="filled-buy-marker"))
        if not item.get("annotations"):
            text(nodes, .95, 2.48, 11.433, .29, item["fill_text"], 14, MUTED)
    for i, (heading, detail) in enumerate(item["scheduled_facts"]):
        x = .7 + i*4.05
        rect(nodes, x, 5.75, 3.833, .61, name="scheduled-fact")
        text(nodes, x+.25, 5.94, 3.333, .27, f"{heading} · {detail}", 14, TEAL, True)


def qoder_cards(nodes, item):
    usage = item["qoder_usage"]
    numbers = [usage.get(k) for k in ("test_count", "deployed_agents", "refusals", "defects_found")]
    active = usage.get("active_trading_agents")
    active_text = "Trading roles not counted" if active is None else f"{active} active trading roles"
    summaries = [("Desktop tests", "Build + operate;\none limits file."),
                 ("Cloud agents deployed", active_text+";\npolicies, Vault + Identity."),
                 ("Safety refusals", "Clarify unsafe tasks;\none reusable Skill."),
                 ("Defects found", "Qoder regression tests;\nfixed before next session.")]
    for i, (number, (heading, detail)) in enumerate(zip(numbers, summaries)):
        x, y = .7+(i%2)*6.1, 2.22+(i//2)*1.88
        rect(nodes, x, y, 5.833, 1.65, name="qoder-contribution")
        text(nodes, x+.25, y+.30, 1.85, 1.05, "—" if number is None else str(number),
             66, TEAL, True, name="contribution-number")
        text(nodes, x+2.25, y+.25, 3.333, .45, heading, 18, INK, True)
        text(nodes, x+2.25, y+.84, 3.333, .63, detail, 18)
    text(nodes, .7, 6.05, CONTENT_WIDTH, .29,
         "One owner directing Qoder · 21 written tasks · every report on record", 18, MUTED)


def attribution_tiles(nodes, item):
    for i, (heading, amount) in enumerate(item["attribution_tiles"]):
        x = .7+i*4.05
        accent = MUTED if heading == "Fees" else AMBER if amount is not None and amount < 0 else TEAL
        rect(nodes, x, 2.22, 3.833, 2.26, name="attribution-tile")
        text(nodes, x+.25, 2.49, 3.333, .35, heading, 20, INK if accent == AMBER else accent, True)
        if accent == AMBER:
            rect(nodes, x+.25, 3.0, 3.333, 1.23, INK, INK, name="loss-value-background")
        text(nodes, x+(.43 if accent == AMBER else .25), 3.1, 2.973 if accent == AMBER else 3.333, 1.1,
             "—" if amount is None else money(amount), 48 if amount is not None and abs(amount) >= 1000 else 66,
             accent, True, name="attribution-value")
    rect(nodes, .7, 4.77, CONTENT_WIDTH, .69, name="attribution-net")
    text(nodes, .95, 4.99, 11.433, .31,
         item.get("net_caption", "Net " + money(item["net"]) + "   ·   Unassigned " + money(item["residual"])), 20, INK, True)
    text(nodes, .7, 5.82, CONTENT_WIDTH, .52,
         item.get("attribution_note", "Estimated share-value changes, not synchronized attribution.\nWe cannot split overnight and intraday returns yet."), 18, MUTED)


def slide_layout(item, index):
    """Return named, testable primitives; backgrounds never consume the safe margin."""
    nodes = []
    dark = index in (1, 12)
    foreground = PAGE if dark else INK
    text(nodes, .7, .7, 10.9, .22, f"OVERNIGHT TILT · {index:02d}", 12,
         PAGE if dark else TEAL, True, name="section-tag")
    title_y = 1.05
    text(nodes, .7, title_y, CONTENT_WIDTH, .94, "Overnight tilt" if index == 1 else item["title"], 32,
         foreground, True, name="slide-title")
    if not dark:
        line(nodes, .7, 2.12, WIDTH-.7, 2.12, name="title-rule")
    if index == 1:
        text(nodes, .7, 2.22, CONTENT_WIDTH, 1.45, item["title"], 48, PAGE, True, name="opening-hero")
        for i, (heading, detail) in enumerate(item["chips"]):
            x = .7 + i*4.05
            rect(nodes, x, 4.20, 3.833, 1.31, INK, TEAL, name="opening-chip")
            text(nodes, x+.25, 4.45, 3.333, .4, heading, 20, PAGE, True)
            text(nodes, x+.25, 5.0, 3.333, .26, detail, 14, PAGE)
        text(nodes, .7, 6.04, CONTENT_WIDTH, .3, "Moomoo × Qoder challenge · simulated funds", 14, PAGE)
    elif index == 2:
        rect(nodes, .7, 2.22, 7.6, 4.12, name="sharpe-card")
        labels = [row[0] for row in item["table"]]
        sharpe = [None if row[3] == "Not available" else float(row[3]) for row in item["table"]]
        if all(v is not None for v in sharpe):
            chart_node(nodes, .95, 2.57, 7.1, 3.45, "sharpe", labels=labels, values=sharpe)
        else:
            text(nodes, .95, 3.4, 7.1, .8, "Backtest values not available.", 20, MUTED)
        rect(nodes, 8.57, 2.22, 4.063, 4.12, name="sharpe-stat")
        text(nodes, 8.82, 2.62, 3.563, 1.18, "—" if sharpe[0] is None else decimal(sharpe[0]),
             80, TEAL, True, name="sharpe-number")
        text(nodes, 8.82, 3.95, 3.563, .35, "Sharpe, 2010–2026", 20, INK, True)
        text(nodes, 8.82, 4.63, 3.563, 1.43,
             "Drawdown + 5th-percentile six-day loss: report.\nNo costs or ETF tracking.", 18, MUTED)
    elif index == 3:
        rect(nodes, .7, 2.22, 5.12, 3.13, name="fee-card")
        text(nodes, .95, 2.78, 4.62, 1.2, "—" if item["fee"] is None else f"${item['fee']:.2f}",
             88, TEAL, True, name="fee-number")
        text(nodes, .95, 4.35, 4.62, .4, "per order, flat", 20, INK, True)
        rect(nodes, 6.09, 2.22, 6.543, 3.13, name="fee-comparison")
        text(nodes, 6.34, 2.49, 6.043, .4, "Live account", 20, INK, True)
        line(nodes, 6.34, 2.96, 7.94, 2.96, AMBER, "fee-warning")
        text(nodes, 6.34, 3.08, 6.043, .48, "~500 trades a year · too costly", 18)
        line(nodes, 6.34, 3.74, 12.383, 3.74)
        text(nodes, 6.34, 3.96, 6.043, .4, "Competition", 20, TEAL, True)
        text(nodes, 6.34, 4.58, 6.043, .4,
             "About " + money(None if item["fee"] is None else item["fee"]*4) + " a day · two round trips", 18)
        text(nodes, .7, 5.82, CONTENT_WIDTH, .52,
             "A known overnight effect becomes tradable here; slippage is still a risk.", 20)
    elif index == 4:
        for i, (heading, detail) in enumerate(item["tiles"]):
            x, y = .7+(i%3)*4.05, 2.22+(i//3)*2.13
            rect(nodes, x, y, 3.833, 1.88, name="rejection-tile")
            # Native diagonal strokes avoid dependence on an unsupported cross glyph.
            line(nodes, x+.26, y+.3, x+.44, y+.48, AMBER, "amber-cross")
            line(nodes, x+.26, y+.48, x+.44, y+.3, AMBER, "amber-cross")
            text(nodes, x+.65, y+.25, 2.933, .58, heading, 20, INK, True)
            text(nodes, x+.25, y+.99, 3.333, .63, detail, 18)
    elif index == 5:
        architecture(nodes)
    elif index == 6:
        risk_ladder(nodes, item)
    elif index == 7:
        live_day(nodes, item)
    elif index in (8, 9):
        failure_pairs(nodes, item)
    elif index == 10:
        qoder_cards(nodes, item)
    elif index == 11:
        attribution_tiles(nodes, item)
    elif index == 12:
        text(nodes, .7, 2.4, 7.0, 1.22, "—" if item["return"] is None else percent(item["return"]),
             88, PAGE, True, name="closing-return")
        text(nodes, .7, 3.89, CONTENT_WIDTH, .43, item["risk_caption"], 20, PAGE, True)
        text(nodes, .7, 4.69, CONTENT_WIDTH, .88, item["paragraph"], 20, PAGE, name="sample-paragraph")
        rect(nodes, .7, 5.96, CONTENT_WIDTH, .43, INK, TEAL, name="final-placeholder")
        text(nodes, .95, 6.07, 11.433, .24, "Final numbers after the 27 Nov close", 12, PAGE, True)
    text(nodes, .7, 6.58, 10.65, .22, item.get("source_short", "report/data.json"),
         12, PAGE if dark else MUTED, name="source-footer")
    text(nodes, 11.633, 6.58, 1.0, .22, f"{index} / 12", 12,
         PAGE if dark else MUTED, name="page-footer", align="right")
    return dict(background=INK if dark else PAGE, nodes=nodes)


def _font(font, size=12, color=MUTED, bold=False):
    from pptx.dml.color import RGBColor
    from pptx.util import Pt

    font.name, font.size, font.bold = FONT, Pt(size), bold
    font.color.rgb = RGBColor.from_string(color)


def _native_chart(slide, node):
    from pptx.chart.data import CategoryChartData
    from pptx.dml.color import RGBColor
    from pptx.enum.chart import XL_CHART_TYPE, XL_DATA_LABEL_POSITION, XL_MARKER_STYLE
    from pptx.enum.dml import MSO_LINE_DASH_STYLE
    from pptx.oxml.xmlchemy import OxmlElement
    from pptx.util import Inches, Pt

    data = CategoryChartData()
    is_bar = node["kind"] == "sharpe"
    data.categories = node["labels"] if is_bar else [p[0] for p in node["points"]]
    data.add_series("Sharpe" if is_bar else "Account value", node["values"] if is_bar else [p[1] for p in node["points"]])
    if not is_bar and node["reference"] is not None:
        data.add_series("Start reference", [node["reference"]]*len(node["points"]))
    chart = slide.shapes.add_chart(XL_CHART_TYPE.BAR_CLUSTERED if is_bar else XL_CHART_TYPE.LINE,
                                  Inches(node["x"]), Inches(node["y"]), Inches(node["w"]), Inches(node["h"]), data).chart
    _font(chart.font, 12)
    chart.has_legend = False
    chart.chart_style = 2
    for axis in (chart.category_axis, chart.value_axis):
        _font(axis.tick_labels.font, 12)
        axis.format.line.color.rgb = RGBColor.from_string(HAIRLINE)
    chart.value_axis.has_major_gridlines = not is_bar
    if not is_bar:
        chart.value_axis.major_gridlines.format.line.color.rgb = RGBColor.from_string(HAIRLINE)
    plot_area = chart._chartSpace.find(".//{http://schemas.openxmlformats.org/drawingml/2006/chart}plotArea")
    layout = plot_area.find("{http://schemas.openxmlformats.org/drawingml/2006/chart}layout")
    if layout is None:
        layout = OxmlElement("c:layout")
        plot_area.insert(0, layout)
    manual = OxmlElement("c:manualLayout")
    fractions = (.34, .08, .60, .82) if is_bar else (.10, .08, .85, .76)
    for tag, val in [("layoutTarget", "inner"), ("xMode", "factor"), ("yMode", "factor"),
                     ("wMode", "factor"), ("hMode", "factor"), *zip(("x", "y", "w", "h"), fractions)]:
        element = OxmlElement("c:"+tag)
        element.set("val", str(val))
        manual.append(element)
    layout.append(manual)
    if is_bar:
        chart.category_axis.reverse_order = True
        chart.value_axis.minimum_scale = 0
        chart.value_axis.maximum_scale = max(node["values"])*1.22
        chart.value_axis.tick_labels.number_format = '0.00'
        chart.plots[0].gap_width = 85
        chart.plots[0].has_data_labels = True
        labels = chart.plots[0].data_labels
        labels.position = XL_DATA_LABEL_POSITION.OUTSIDE_END
        labels.number_format, labels.show_value = '0.00', True
        _font(labels.font, 14, INK, True)
        for i, point in enumerate(chart.series[0].points):
            point.format.fill.solid()
            point.format.fill.fore_color.rgb = RGBColor.from_string(TEAL if i == 0 else MUTED)
            point.format.line.fill.background()
    else:
        chart.value_axis.tick_labels.number_format = '$#,##0'
        low, high = equity_range(node["points"], node["reference"])
        chart.value_axis.minimum_scale, chart.value_axis.maximum_scale = low, high
        chart.value_axis.major_unit = max(100, math.ceil((high-low)/400)*100)
        for i, series in enumerate(chart.series):
            series.format.line.color.rgb = RGBColor.from_string(TEAL if i == 0 else MUTED)
            series.format.line.width = Pt(2.5 if i == 0 else 1)
            series.marker.style = XL_MARKER_STYLE.CIRCLE if i == 0 else XL_MARKER_STYLE.NONE
            if i == 0:
                series.marker.size = 5
                series.marker.format.fill.solid()
                series.marker.format.fill.fore_color.rgb = RGBColor.from_string(TEAL)
            else:
                series.format.line.dash_style = MSO_LINE_DASH_STYLE.DASH
    return chart


def _pptx_node(slide, node):
    from pptx.dml.color import RGBColor
    from pptx.enum.dml import MSO_LINE_DASH_STYLE
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
    from pptx.util import Inches, Pt

    if node["type"] == "chart":
        _native_chart(slide, node)
        slide.shapes[-1].name = node["name"]
        return
    x, y, w, h = [Inches(node[k]) for k in ("x", "y", "w", "h")]
    if node["type"] == "text":
        shape = slide.shapes.add_textbox(x, y, w, h)
        frame = shape.text_frame
        frame.word_wrap = False  # wrapping was decided once in the common geometry
        frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
        frame.vertical_anchor = MSO_ANCHOR.TOP
        for i, content in enumerate(node["text"].split("\n")):
            paragraph = frame.paragraphs[0] if i == 0 else frame.add_paragraph()
            paragraph.text = content
            _font(paragraph.font, node["size"], node["color"], node["bold"])
            paragraph.space_before = paragraph.space_after = Pt(0)
            paragraph.line_spacing = 1.08
            paragraph.alignment = PP_ALIGN.RIGHT if node["align"] == "right" else PP_ALIGN.CENTER if node["align"] == "center" else PP_ALIGN.LEFT
    elif node["type"] == "line":
        # A connector accepts signed endpoints; no negative-size rectangles.
        from pptx.enum.shapes import MSO_CONNECTOR
        shape = slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, x, y, x+w, y+h)
        shape.line.color.rgb = RGBColor.from_string(node["color"])
        shape.line.width = Pt(1.5 if node["name"] in ("amber-cross", "buy-leader") else 1)
        if node["dashed"]:
            shape.line.dash_style = MSO_LINE_DASH_STYLE.DASH
    else:
        kind = MSO_SHAPE.RIGHT_ARROW if node["type"] == "arrow" else MSO_SHAPE.OVAL if node["type"] == "dot" else MSO_SHAPE.ROUNDED_RECTANGLE if node["rounded"] else MSO_SHAPE.RECTANGLE
        shape = slide.shapes.add_shape(kind, x, y, w, h)
        shape.fill.solid()
        shape.fill.fore_color.rgb = RGBColor.from_string(node.get("fill", node.get("color", CARD)))
        shape.line.color.rgb = RGBColor.from_string(node.get("stroke", node.get("color", HAIRLINE)))
        if node.get("rounded"):
            shape.adjustments[0] = .10
        if node.get("dashed"):
            shape.line.dash_style = MSO_LINE_DASH_STYLE.DASH
        _font(shape.text_frame.paragraphs[0].font)
    shape.name = node["name"]


def _svg_text(node):
    size, x, y, w = node["size"], node["x"]*96, node["y"]*96, node["w"]*96
    anchor = {"left": "start", "right": "end", "center": "middle"}[node["align"]]
    tx = x if anchor == "start" else x+w if anchor == "end" else x+w/2
    spans = ''.join(f'<tspan x="{tx:.2f}" y="{y+size*4/3*(.92+i*1.08):.2f}">{html.escape(s)}</tspan>' for i, s in enumerate(node["text"].split("\n")))
    return f'<text font-family="Arial" font-size="{size*4/3:.2f}" fill="#{node["color"]}" font-weight="{"bold" if node["bold"] else "normal"}" text-anchor="{anchor}">{spans}</text>'


def _svg_chart(node):
    px, py, pw, ph = [v*96 for v in plot_bounds(node)]
    parts = []
    def label(x, y, content, anchor="start", color=MUTED, size=12, bold=False):
        parts.append(f'<text x="{x:.2f}" y="{y:.2f}" font-family="Arial" font-size="{size*4/3:.2f}" text-anchor="{anchor}" fill="#{color}" font-weight="{"bold" if bold else "normal"}">{html.escape(str(content))}</text>')
    if node["kind"] == "sharpe":
        maximum = max(node["values"])*1.22
        for i, (heading, amount) in enumerate(zip(node["labels"], node["values"])):
            y = py+ph*(i+.5)/3
            label(px-12, y+5, heading, "end", INK)
            parts.append(f'<rect x="{px:.2f}" y="{y-18:.2f}" width="{pw*amount/maximum:.2f}" height="36" fill="#{TEAL if i == 0 else MUTED}"/>')
            label(px+pw*amount/maximum+9, y+5, decimal(amount), color=INK, size=14, bold=True)
    else:
        points, reference = node["points"], node["reference"]
        low, high = equity_range(points, reference)
        unit = max(100, math.ceil((high-low)/400)*100)
        yy = lambda v: py+ph*(high-v)/(high-low)
        xx = lambda i: px+pw*i/(len(points)-1)
        for amount in range(low, high+1, unit):
            y = yy(amount)
            parts.append(f'<path d="M{px:.2f} {y:.2f}H{px+pw:.2f}" stroke="#{HAIRLINE}"/>')
            label(px-10, y+5, money(amount), "end")
        if reference is not None:
            parts.append(f'<path d="M{px:.2f} {yy(reference):.2f}H{px+pw:.2f}" stroke="#{MUTED}" stroke-dasharray="6 6"/>')
        poly = ' '.join(f'{xx(i):.2f},{yy(v):.2f}' for i, (_, v) in enumerate(points))
        parts.append(f'<polyline points="{poly}" fill="none" stroke="#{TEAL}" stroke-width="3.33"/>')
        for i, (heading, amount) in enumerate(points):
            parts.append(f'<circle cx="{xx(i):.2f}" cy="{yy(amount):.2f}" r="3" fill="#{TEAL}"/>')
            if i in (0, len(points)-1) or len(points) <= 8 or i%2 == 0:
                label(xx(i), py+ph+24, heading, "middle")
    return '<g role="img" aria-label="'+('Sharpe comparison' if node["kind"] == "sharpe" else 'Account value at check times, dollars')+'">'+''.join(parts)+'</g>'


def svg_layout(layout):
    parts = []
    for node in layout["nodes"]:
        kind = node["type"]
        x, y, w, h = [node[k]*96 for k in ("x", "y", "w", "h")]
        if kind == "text":
            body = _svg_text(node)
        elif kind == "chart":
            body = _svg_chart(node)
        elif kind == "line":
            body = f'<path d="M{x:.2f} {y:.2f}L{x+w:.2f} {y+h:.2f}" stroke="#{node["color"]}" stroke-width="{2 if node["name"] == "amber-cross" else 1.33}"'+(' stroke-dasharray="6 6"' if node["dashed"] else '')+'/>'
        elif kind == "arrow":
            body = f'<path d="M{x:.2f} {y+h*.25:.2f}H{x+w*.6:.2f}V{y:.2f}L{x+w:.2f} {y+h*.5:.2f}L{x+w*.6:.2f} {y+h:.2f}V{y+h*.75:.2f}H{x:.2f}Z" fill="#{node["color"]}"/>'
        elif kind == "dot":
            body = f'<ellipse cx="{x+w/2:.2f}" cy="{y+h/2:.2f}" rx="{w/2:.2f}" ry="{h/2:.2f}" fill="#{node["color"]}"/>'
        else:
            body = f'<rect x="{x:.2f}" y="{y:.2f}" width="{w:.2f}" height="{h:.2f}" rx="{min(w,h)*.10 if node["rounded"] else 0:.2f}" fill="#{node["fill"]}" stroke="#{node["stroke"]}"'+(' stroke-dasharray="6 6"' if node["dashed"] else '')+'/>'
        parts.append(f'<g data-name="{html.escape(node["name"], quote=True)}">{body}</g>')
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH*96:.3f} {HEIGHT*96:.0f}" style="background:#{layout["background"]}" role="img">'+''.join(parts)+'</svg>'


def build(slides, out):
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.util import Inches

    out = Path(out)
    presentation = Presentation()
    presentation.slide_width, presentation.slide_height = Inches(WIDTH), Inches(HEIGHT)
    for index, item in enumerate(slides, 1):
        layout = slide_layout(item, index)
        slide = presentation.slides.add_slide(presentation.slide_layouts[6])
        slide.background.fill.solid()
        slide.background.fill.fore_color.rgb = RGBColor.from_string(layout["background"])
        for node in layout["nodes"]:
            _pptx_node(slide, node)
        slide.notes_slide.notes_text_frame.text = item["notes"]
    presentation.save(out / "overnight-tilt-draft.pptx")
    build_preview(slides, out, native_rebuilt=True)


def build_preview(slides, out, *, native_rebuilt=False):
    out = Path(out)
    sections = [f'<section id="slide-{index}" aria-label="{html.escape(item["title"], quote=True)}">{svg_layout(slide_layout(item, index))}</section>'
                for index, item in enumerate(slides, 1)]
    preview = '''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Overnight Tilt — five-minute pitch</title><style>
*{box-sizing:border-box}body{margin:0;background:#14213D;font-family:Arial,sans-serif}section{width:min(100%,1280px);aspect-ratio:13.333/7.5;margin:24px auto;box-shadow:0 8px 32px #0004}svg{display:block;width:100%;height:100%}aside.artifact-status{margin:16px auto;padding:12px 24px;max-width:1280px;background:#F7F5EF;color:#14213D;font-size:16px}body.review{width:1280px}body.review aside.artifact-status{display:none}body.review section{width:1280px;height:720px;margin:0;box-shadow:none}@media print{@page{size:13.333in 7.5in;margin:0}section{width:100%;height:7.5in;margin:0;box-shadow:none;break-after:page}}
</style></head><body>''' + ('' if native_rebuilt else '<aside class="artifact-status">Web preview only. The editable PPTX was not rebuilt and retains the earlier content.</aside>') + ''.join(sections) + '''<script>document.addEventListener('keydown',e=>{if(!['ArrowRight','ArrowLeft','PageDown','PageUp'].includes(e.key))return;const s=[...document.querySelectorAll('section')],i=s.reduce((best,x,j)=>Math.abs(x.getBoundingClientRect().top)<Math.abs(s[best].getBoundingClientRect().top)?j:best,0);s[Math.min(s.length-1,Math.max(0,i+(['ArrowRight','PageDown'].includes(e.key)?1:-1)))].scrollIntoView();e.preventDefault()});</script></body></html>'''
    (out / "pitch-preview.html").write_text(preview, encoding="utf-8")
    (out / "pitch-content.json").write_text(json.dumps(slides, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _scheduled_facts(data):
    # Clock-mapped canonical runs, not supervised mechanics or ad-hoc retry attempts.
    scheduled = []
    for cycle in data.get("cycles", []):
        stamp = cycle.get("started_et")
        if not stamp or cycle.get("outcome") == "DRY_RUN":
            continue
        clock = dt.datetime.fromisoformat(stamp).strftime("%H:%M")
        role = cycle.get("run_type")
        expected = clock.endswith(":00") if role == "risk_check" else clock == {
            "morning_reduce": "09:35", "evening_build": "15:40", "daily_report": "16:15"}.get(role)
        if expected:
            scheduled.append(cycle)
    if not scheduled:
        return [("—", "scheduled runs"), ("—", "failures"), ("—", "cycle timing")]
    failures = sum(c.get("outcome") not in ("EXECUTED", "HOLD", "REPORTED") for c in scheduled)
    seconds = [value(c.get("metrics", {}).get("duration_seconds", c.get("seconds"))) for c in scheduled]
    seconds = [s for s in seconds if s is not None]
    timing = "under 90s" if seconds and max(seconds) < 90 else decimal(max(seconds), 0)+"s max" if seconds else "Not available"
    return [(str(len(scheduled)), "scheduled runs"), (str(failures), "failures"), (timing, "cycles")]


def pitch_slides(data):
    m, a, limits = data["metrics"], data["attribution"], data["limits_snapshot"]
    ret, equity = value(m["return_vs_reference_pct"]), value(m["latest_equity_usd"])
    risk = limits["risk"]
    derisk, kill = risk["derisk_equity_usd"], risk["kill_equity_usd"]
    latest_stamp = data.get("latest_observation", {}).get("timestamp_et") if data.get("latest_observation") else None
    latest_stamp = latest_stamp or next((o["timestamp_et"] for o in reversed(data["equity_observations"]) if o.get("timestamp_et")), None)
    coverage = dt.datetime.fromisoformat(latest_stamp).strftime("%d Nov · %H:%M ET") if latest_stamp else "recorded checks"
    result = "No account results yet" if ret is None else ("Down " if ret < 0 else "Up " if ret > 0 else "Flat at ") + f"{abs(ret):.2f}% at the latest check"
    if equity is not None and equity > derisk:
        result += ".\nLoss triggers untouched."
    else:
        result += "."
    caption = coverage + (" · account equity not available" if equity is None else " · sell-all trigger reached" if equity <= kill else " · reduce-risk trigger reached" if equity <= derisk else " · both loss triggers untouched")
    rows = data["backtest"]["rows"]
    chosen = [next((r for r in rows if r["period"] == "2010+" and r["variant"].startswith(prefix)), None) for prefix in
              ("overnight 1.3x / intraday 0.4x +", "buy&hold 1.0x", "max leverage 2.0x all day")]
    table = [[label, percent(value(r["annual_return_pct"])) if r else "Not available",
              percent(value(r["volatility_pct"])) if r else "Not available",
              decimal(value(r["sharpe"])) if r else "Not available"]
             for label, r in zip(("Our overnight tilt", "Buy and hold", "Maximum leverage"), chosen)]
    observations = [o for o in data["equity_observations"] if o.get("timestamp_et") and value(o["equity_usd"]) is not None]
    points = []
    seen_dates = set()
    for i, observation in enumerate(observations):
        stamp = dt.datetime.fromisoformat(observation["timestamp_et"])
        label = stamp.strftime("%m/%d %H:%M") if i == len(observations)-1 else stamp.strftime("%m/%d") if stamp.date() not in seen_dates else ""
        seen_dates.add(stamp.date())
        points.append((label, round(value(observation["equity_usd"]))))
    fills, annotations = [], []
    for order in data["orders"]:
        qty, price = value(order["filled_qty"]), value(order["fill_price"])
        if not qty or price is None or order.get("fill_valid") is False or order.get("side", "BUY") != "BUY":
            continue
        fill = f"{qty:g} {order['symbol']} @ ${price:.2f}"
        fills.append(fill)
        matched = [i for i, o in enumerate(observations) if o.get("source_path") in order.get("source_paths", [])]
        index = next((i for i in matched if observations[i].get("kind") == "execution_after"), matched[0] if matched else None)
        annotations.append(dict(text=fill, point_index=index, source_paths=order.get("source_paths", []),
                                timestamp_basis="associated account check, not the exact fill timestamp"))
    contributions = [p["symbol"] + " " + money(value(p["marked_pnl_estimate_usd"])) for p in a["positions"]]
    usage = dict(data.get("qoder_usage", {}))
    defects = usage.get("defects_found")
    defect_label = "Regression defects" if defects is None else f"{defects} regression defects"
    fees = value(m["production_fee_estimate_usd"])
    tile_values = {p["symbol"]: value(p["marked_pnl_estimate_usd"]) for p in a["positions"]}
    overnight, intraday = limits["core"]["overnight_target_exposure"], limits["core"]["intraday_target_exposure"]
    def slide(title, body, source, short, notes, **extra):
        return dict(title=title, body=body, source=source, source_short=short, notes=notes, **extra)
    slides = [
        slide("More Nasdaq risk overnight.\nLess during the day.",
              [f"{overnight:.2f}× overnight; {intraday:.2f}× intraday, only while the trend is up.", "Skip the cash session after a gain above 1.50%.", "Paper funds; no borrowing, shorts or options."],
              "STRATEGY.md §§1,3 · report/data.json → limits_snapshot", "STRATEGY §§1,3 · limits snapshot",
              "20 seconds. Give the strategy in one sentence, then the switch and skip rule. The small stock basket is disabled.", kind="title",
              chips=[(f"{overnight:.2f}× overnight", "While the trend is up"), (f"{intraday:.2f}× intraday", "Skip after a >1.50% gain"),
                     ((str(usage["active_trading_agents"]) if usage.get("active_trading_agents") is not None else "3") + " cloud agents", "Code-verified handoffs")]),
        slide("The backtest favours\nour risk-adjusted exposure.", [],
              "STRATEGY.md §1 · report/data.json → backtest (2010+)", "Backtest · 2010+ exposure model",
              "25 seconds. Compare the three data-sourced Sharpe values. This historical exposure model excludes costs, ETF tracking, caps and agent execution.", kind="backtest", table=table),
        slide("The competition's fee rule\nmakes the tilt affordable.",
              ["The rule charges a flat stock or ETF order fee.", "Two round trips cost about four dollars on a $100,000 account.", "Few scheduled rebalances; ignore gaps below $1,500.", "Real commissions and slippage made this unattractive in our own account."],
              "STRATEGY.md §1 · report/data.json → limits_snapshot.competition_rules / core", "STRATEGY §1 · competition fee rules",
              "25 seconds. The fixed fee rule is a reason for choosing this competition, not a guarantee that execution slippage is small.", kind="fee",
              fee=limits["competition_rules"]["fees"]["stock_platform_fee_per_order_usd"]),
        slide("We refused trades without\nevidence or enough time.",
              ["No options, maximum leverage or unvalidated stock factors.", "Breakouts and index dip-buying did not pass our research.", "The stock basket's 16.5-minute screen was too slow; we disabled it.", "No new evening build on the final half-day."],
              "STRATEGY.md §§2,3 · report/data.json → strategy / failures", "STRATEGY §§2,3 · failed ideas archive",
              "25 seconds. Failed ideas remain in the evidence archive; we did not select them after seeing competition results.", kind="rejections",
              tiles=[("Options", "Outside our chosen scope."), ("Maximum leverage", "Lower risk-adjusted result."), ("Breakout picking", "Research did not pass."),
                     ("Stock factors", "Not validated."), ("Index dip-buying", "No convincing edge."), ("Slow stock screen", "16.5 minutes; disabled.")]),
        slide("Code hands off; only the Executor\ncan place orders.", [],
              "report/data.json → architecture · tools/run_cycle.py", "Architecture · run_cycle.py",
              "30 seconds. Desktop code verifies exposure and targets before each handoff. Three specialist cloud roles have separate tool permissions; post-execution verification uses another auditor session. Read-only cloud watches cannot trade; desktop downtime leaves positions exposed.", kind="architecture"),
        slide("Loss rules halve targets\nat " + money(derisk) + ".", [],
              "report/data.json → limits_snapshot / risk_controls", "Limits snapshot · fresh paper-account checks",
              "25 seconds. Targets halve at the reduction level and go to zero at the exit level. Account identity, whole shares and approval are also required. Tests check code guards, not every runtime failure scenario.", kind="risk", equity=equity, derisk=derisk, kill=kill,
              cap=limits["self_limits"]["max_single_ticker_buy_usd"], cards=[(money(derisk), "Halve normal targets\nRecheck each run"),
                  (money(kill), "Sell holdings\nNo new buys"), ("Cash only", money(limits["self_limits"]["max_single_ticker_buy_usd"])+" per ticker\n20 orders/day · 8 positions")]),
        slide("The account at every check:\ngains can reverse quickly.", [],
              "report/data.json → orders / equity_observations · latest recorded checks; equal spacing", "Account checks through latest session · equal spacing · time proxies",
              "30 seconds. The full account-check sequence includes independent post-execution audit marks when supplied. The first two buy markers describe the initial build, not the only trades. Dates identify each session; equal spacing is not elapsed time. Refer to full run logs for later fills and cancellation. The latest session may be partial.", kind="equity",
              fill_text=" · ".join(fills[:2]) if fills else "No filled orders recorded.", points=points,
              reference=None if value(m["reference_equity_usd"]) is None else round(value(m["reference_equity_usd"])), annotations=annotations[:2], scheduled_facts=_scheduled_facts(data)),
        slide("What broke in the data\n→ what we changed.",
              ["Negative practice cash → use only the competition account.", "Unreliable cloud files → loss rules need no saved state.", "No agent clock; wrong model average → desktop timing and a pinned trend.", defect_label+" found by Qoder's tests → fixed before the next session."],
              "report/data.json → failures · fixed in commit 75a9b7a · tests/", "Failures archive · Qoder regression tests",
              "25 seconds. Persistence was a documentation finding, not a successful probe. Qoder's regression tests found the defects, fixed before the next session; passing offline tests are not a new order test.", kind="failure_pairs",
              pairs=[("Negative practice cash", "Competition account only"), ("Unreliable cloud files", "Stateless loss rules"),
                     ("No clock; wrong model average", "Desktop timing + pinned trend"), (defect_label+" · Qoder tests", "Fixed before the next session")]),
        slide("What broke in the hand-offs\n→ what we changed.",
              ["Child HTTP 401 → revise Vault bindings; root cause unproven.", "Coordinator stalled twice → desktop sequences the specialists.", "Executor refused missing approval → pass approval explicitly.", "A refusal was called a trade → correct the record, retain the original."],
              "report/data.json → failures / corrections · handoff/reports/009–016", "Failures + corrections · reports 009–016",
              "30 seconds. These are our strongest operational lessons. Generic model errors do not identify a provider cause. The safe refusal counts as zero orders, not a third fill.", kind="failure_pairs",
              pairs=[("Child HTTP 401", "Revise Vault; root cause unproven"), ("Coordinator stalled twice", "Desktop sequences specialists"),
                     ("Executor: approval missing", "Pass same-cycle approval explicitly"), ("Refusal mislabeled as trade", "Correct record; retain original")]),
        slide("Built with Qoder:\nbuilt, deployed, tested, and said no.",
              ["One owner directed Qoder through the handoff file protocol.", "The owner wrote every brief and reviewed every report; Qoder built and operated.",
               "For the hand-off script, Qoder wrote its tests, found defects, documented its contract, and hardened it in TASK019.",
               "One limits file feeds generated prompts; the reusable Skill covers safe setup, review and pause steps."],
              "report/data.json → qoder_usage · handoff/reports/002,003,005,006,009,016,019 · risk_limits.yaml · skills/overnight-tilt-cycle/", "Qoder usage · reports 002–019 · tests · limits · Skill",
              "20 seconds. One owner directed Qoder: he wrote every brief and reviewed every report; Qoder built and operated. For the hand-off script, Qoder wrote tests, found defects, documented its contract and subsequently hardened it in TASK019. Counts and evidence citations come from qoder_usage; missing counts are not invented. Reuse needs new account, Identity, templates and Vault.", kind="qoder", qoder_usage=usage),
        slide("QQQ drove the first day's loss;\nTQQQ offset part.",
              ["Share-value changes: " + " · ".join(contributions), "Trading fees: about " + money(fees) + ".", money(value(a["equity_reconciliation_residual_usd"])) + " remains unassigned because the account totals differ.", "We cannot split overnight and intraday returns yet."],
              "report/data.json → attribution / metrics", "Attribution estimates · account reconciliation",
              "25 seconds. The split is estimated from saved share values and fill costs. The unassigned difference is left visible, not forced into a sleeve.", kind="attribution",
              attribution_tiles=[("QQQ", tile_values.get("QQQ")), ("TQQQ", tile_values.get("TQQQ")), ("Fees", None if fees is None else -fees)],
              net=value(a.get("net_marked_pnl_estimate_usd")), residual=value(a["equity_reconciliation_residual_usd"])),
        slide(result, [], "report/data.json → metrics · final numbers after the 27 Nov close", "Account metrics · sampled results, not a performance guarantee",
              "20 seconds. Account value and return include earlier setup tests. Final numbers after the 27 Nov close. Give the short sample-size paragraph once, then invite review of design, controls and evidence.", kind="close",
              cards=[("Account value", money(equity)), ("Return since start", percent(ret)), ("Largest drop seen", percent(value(m["sampled_max_drawdown_pct"]))+"\nat our check times")],
              paragraph=SAMPLE, **{"return": ret}, risk_caption=caption),
    ]
    operations = data.get("operations")
    if operations and operations.get("dates"):
        day = operations["dates"][-1]
        attr = day["attribution"]
        partial = day["coverage"]["status"] == "PARTIAL"
        overnight_pnl = value(attr["overnight_usd"])
        intraday_pnl = value(attr["partial_intraday_usd"] if partial else attr["intraday_usd"])
        end = attr["endpoints"].get("latest_hold" if partial else "daily_report")
        start = attr["endpoints"].get("previous_daily_report")
        net = value(end["equity"]) - value(start["equity"]) if start and end else None
        latest_fees = value(day["fees"]["total_estimate_usd"])
        cost = operations["shortfall_summary"]["roundtrip"]["weighted_bp"]
        slides[10] = slide("Gaps reversed the gain;\nlatest session is partial." if partial else "Overnight and intraday legs;\naccount marks, not exact clocks.",
                           [day["date"] + ": previous report → morning post-fill " + money(overnight_pnl) + ".",
                            "Morning post-fill → " + ("latest HOLD (partial) " if partial else "evening post-build ") + money(intraday_pnl) + ".",
                            "Cash-reconciled fees " + money(latest_fees) + "; already included in account changes.",
                            "Matched FIFO round-trip benchmark cost " + decimal(value(cost)) + " bp; includes timing, not pure slippage."],
                           "report/data.json → operations · reviews/" + day["date"] + ".md", "Operations review · " + day["date"] + " · account-time proxies",
                           "25 seconds. Show the latest session's two account-reading proxy legs, not exact open-close attribution. Prefer independent MATCH post-execution equity. The intraday leg is partial when the evening build is absent. Fees are separate cost disclosure, already included in equity changes; do not subtract twice. Official-benchmark FIFO round trips include timing and market movement, not pure slippage.",
                           kind="attribution", attribution_tiles=[("Overnight", overnight_pnl), ("Intraday · partial" if partial else "Intraday", intraday_pnl), ("Fees", None if latest_fees is None else -latest_fees)],
                           net=net, residual=None, net_caption=day["date"] + " to latest mark " + money(net) + " · fees already included",
                           attribution_note="Account-reading proxy legs, not synchronized attribution.\nOfficial-benchmark round-trip cost " + decimal(value(cost)) + " bp; timing is included.")
    research = data.get("volatility_research")
    if research and research["assessment"]["supports_future_candidate"]:
        slides[7]["title"] = "What broke in the data\n→ fixes and a future candidate."
        slides[7]["pairs"][1] = ("Fixed overnight exposure", "Future: volatility budget")
        slides[7]["body"][1] = "Fixed overnight exposure → consider the declared 10-session volatility budget in a future version only."
        slides[7]["source"] += " · evidence/backtest_vol_scaled.json"
        slides[7]["source_short"] = "Failures + volatility research · future candidate only"
        slides[7]["notes"] = "25 seconds. The volatility budget is a future research candidate, not a live change. Lower full-period volatility and drawdown, with higher Sharpe, come at lower annual return. The 2010–2019 drawdown is worse; the three-night path is a counterfactual, not evidence. Other rows are operational fixes; passing offline tests do not prove runtime safety."
    return slides


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--preview-only", action="store_true", help="Refresh SVG HTML and content JSON only; leave the editable PPTX unchanged")
    args = parser.parse_args()
    out = args.root / "report"
    data = json.loads((out / "data.json").read_text())
    slides = pitch_slides(data)
    if len(slides) != 12:
        raise ValueError("Pitch must contain exactly 12 slides")
    if args.preview_only:
        build_preview(slides, out)
        print(f"Built {len(slides)} SVG preview slides; editable PPTX was NOT rebuilt")
    else:
        build(slides, out)
        print(f"Built {len(slides)} editable slides with native charts and a geometry-matched HTML preview")


if __name__ == "__main__":
    main()
