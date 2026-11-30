#!/usr/bin/env python3
"""Build dashboard/index.html from the real logs. No sample data: an empty source shows "no data yet".

    python3 tools/build_dashboard.py

Reads logs/decision_log.jsonl, logs/cycles/*.json and risk_limits.yaml. Called after every cycle.
"""
from __future__ import annotations

import datetime as dt
import html
import json
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

ROOT = Path(__file__).resolve().parents[1]
ET = ZoneInfo("America/New_York")


def esc(v) -> str:
    return html.escape("" if v is None else str(v))


def load_cycles() -> list[dict]:
    out = []
    for p in sorted((ROOT / "logs" / "cycles").glob("*.json")):
        try:
            data = json.loads(p.read_text())
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            out.append(data | {"_file": p.name})
    return out


def cycle_equity(c: dict):
    """Prefer the independent account read, then executor observations, then the original audit."""
    verified = (c.get("verification") or {}).get("equity")
    if verified is not None:
        return float(verified)
    after = (c.get("execution") or {}).get("equity_after")
    try:
        if after not in (None, ""):
            return float(str(after).replace(",", ""))
    except ValueError:
        pass
    return None if c.get("equity") is None else float(c["equity"])


def money(v) -> str:
    return "–" if v is None else f"${float(v):,.2f}"


def equity_svg(points: list[tuple[str, float]], limits: dict) -> str:
    if len(points) < 2:
        return '<p class="muted">Not enough equity readings for a curve yet.</p>'
    ref, derisk, kill = (float(limits["risk"][k]) for k in ("reference_equity_usd", "derisk_equity_usd", "kill_equity_usd"))
    vals = [v for _, v in points]
    lo, hi = min(vals + [derisk]) - 500, max(vals + [ref]) + 500
    w, h, pad = 880, 240, 46
    x = lambda i: pad + i * (w - pad - 12) / (len(points) - 1)
    y = lambda v: 12 + (hi - v) * (h - 40) / (hi - lo)
    line = " ".join(f"{x(i):.1f},{y(v):.1f}" for i, (_, v) in enumerate(points))
    guides = "".join(
        f'<line x1="{pad}" x2="{w-12}" y1="{y(v):.1f}" y2="{y(v):.1f}" class="{cls}"/>'
        f'<text x="{pad-6}" y="{y(v)+4:.1f}" text-anchor="end" class="axis">{v/1000:.0f}k</text>'
        for v, cls in ((ref, "g-ref"), (derisk, "g-warn")) if lo <= v <= hi)
    return (f'<svg viewBox="0 0 {w} {h}" role="img" aria-label="Equity over time">{guides}'
            f'<polyline points="{line}" class="eq"/>'
            f'<text x="{pad}" y="{h-8}" class="axis">{esc(points[0][0])}</text>'
            f'<text x="{w-12}" y="{h-8}" text-anchor="end" class="axis">{esc(points[-1][0])}</text></svg>'
            f'<p class="muted">Solid line: account equity at each cycle. Grey guide: US$100,000 start. '
            f'Amber guide: the US${derisk:,.0f} level where targets are halved. Kill level US${kill:,.0f} is below the chart unless reached.</p>')


def main() -> None:
    limits = yaml.safe_load((ROOT / "risk_limits.yaml").read_text())
    cycles = load_cycles()
    real = [c for c in cycles if c.get("equity") is not None]
    latest = real[-1] if real else None
    ref = float(limits["risk"]["reference_equity_usd"])
    derisk, kill = float(limits["risk"]["derisk_equity_usd"]), float(limits["risk"]["kill_equity_usd"])

    if latest:
        eq = cycle_equity(latest)
        positions = ((latest.get("verification") or {}).get("positions") or
                     (latest.get("execution") or {}).get("positions_after") or (latest.get("audit") or {}).get("positions") or "none")
        mode = latest.get("risk_mode") or (latest.get("audit") or {}).get("risk_mode") or "normal"
        status = (f'<div class="kpis"><div><span>Equity</span><b>{money(eq)}</b></div>'
                  f'<div><span>Since start</span><b class="{"neg" if eq < ref else "pos"}">{(eq/ref-1)*100:+.2f}%</b></div>'
                  f'<div><span>Risk mode</span><b>{esc(mode)}</b></div>'
                  f'<div><span>Room to halving level</span><b>{money(eq - derisk)}</b></div>'
                  f'<div><span>Room to kill level</span><b>{money(eq - kill)}</b></div></div>'
                  f'<p><b>Positions:</b> {esc(positions)} &nbsp;·&nbsp; <b>Last cycle:</b> {esc(latest.get("cycle_id"))} '
                  f'→ {esc(latest.get("outcome"))} at {esc(latest.get("finished_et"))}</p>')
    else:
        status = '<p class="muted">No data yet: no cycle has read the account.</p>'

    if cycles:
        current = cycles[-1]
        verification = (current.get("verification") or {}).get("status", "NOT_RUN")
        status += f'<p><b>Verification:</b> <span class="tag {"ok" if verification == "MATCH" else "bad"}">{esc(verification)}</span></p>'
        if current.get("outcome") in ("EXECUTION_UNKNOWN", "EXECUTION_MISMATCH") or verification == "MISMATCH":
            status = (f'<div role="alert" class="alert"><b>{esc(current.get("outcome"))} · {esc(verification)}</b>'
                      f'<p>{esc(current.get("reason"))}</p><p>Account observations do not prove which orders ran. Review before retrying.</p></div>') + status

    points = [(dt.datetime.fromisoformat(c["finished_et"]).strftime("%d %b %H:%M"), cycle_equity(c)) for c in real]
    counts = {}
    for c in cycles:
        counts[c.get("outcome")] = counts.get(c.get("outcome"), 0) + 1
    tally = " · ".join(f"{esc(k)}: {v}" for k, v in sorted(counts.items(), key=lambda kv: -kv[1])) or "no cycles yet"

    rows = []
    for c in reversed(cycles):
        orders = "<br>".join(esc(o) for o in (c.get("orders") or [])) or "–"
        tg = c.get("targets_usd")
        targets = ", ".join(f"{esc(k)} {money(v)}" for k, v in tg.items()) if tg else "–"
        verification = (c.get("verification") or {}).get("status", "NOT_RUN")
        cls = {"EXECUTED": "ok", "HOLD": "ok", "REPORTED": "ok", "DRY_RUN": "dry"}.get(c.get("outcome"), "bad")
        if verification == "MISMATCH":
            cls = "bad"
        rows.append(f'<tr><td>{esc(c.get("finished_et", "")[:19].replace("T", " "))}</td><td>{esc(c.get("run_type"))}</td>'
                    f'<td><span class="tag {cls}">{esc(c.get("outcome"))}</span></td><td>{esc(c.get("reason"))}</td>'
                    f'<td><span class="tag {"ok" if verification == "MATCH" else "bad"}">{esc(verification)}</span></td>'
                    f'<td>{esc(c.get("verdict") or "–")}</td><td>{money(cycle_equity(c))}</td><td>{targets}</td>'
                    f'<td class="mono">{orders}</td><td>{esc(c.get("seconds"))}s</td></tr>')
    table = ("<table><thead><tr><th>Finished (ET)</th><th>Cycle</th><th>Outcome</th><th>Reason</th><th>Verification</th><th>Auditor</th>"
             "<th>Equity</th><th>Targets</th><th>Orders</th><th>Took</th></tr></thead><tbody>" + "".join(rows) + "</tbody></table>"
             if rows else '<p class="muted">No cycles yet.</p>')

    lim = limits
    limit_rows = "".join(f"<tr><td>{esc(a)}</td><td>{esc(b)}</td></tr>" for a, b in (
        ("Overnight / intraday exposure", f'{lim["core"]["overnight_target_exposure"]}x / {lim["core"]["intraday_target_exposure"]}x of equity'),
        ("Trend switch (pinned from desktop calculation)", f'on — SMA50 {lim["core"]["trend_switch"]["pinned"]["sma50"]} vs SMA200 {lim["core"]["trend_switch"]["pinned"]["sma200"]}'),
        ("Skip the session after a gain above", f'{float(lim["core"]["skip_intraday_after_prior_day_gain"])*100:.1f}%'),
        ("Per-ticker buy cap (competition rule US$40,000)", money(lim["self_limits"]["max_single_ticker_buy_usd"])),
        ("Halve all targets at equity", money(derisk)), ("Sell everything at equity", money(kill)),
        ("Borrowing, shorting, options", "not allowed"), ("Limits file version", lim["version"])))

    built = dt.datetime.now(ET).strftime("%Y-%m-%d %H:%M ET")
    page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Overnight Tilt — status</title><style>
:root{{--bg:#f7f6f2;--card:#fff;--ink:#1c1d1f;--muted:#6b6f76;--line:#e3e1da;--ok:#1f7a4d;--bad:#b3261e;--warn:#b7791f;--eq:#1f4e79}}
@media (prefers-color-scheme:dark){{:root{{--bg:#16171a;--card:#1f2125;--ink:#ececec;--muted:#9aa0a8;--line:#33363c;--ok:#5fc48f;--bad:#f2867d;--warn:#e0b060;--eq:#7fb3e6}}}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 -apple-system,Segoe UI,Helvetica,Arial,sans-serif}}
main{{max-width:1080px;margin:0 auto;padding:24px 16px 48px}}h1{{font-size:22px;margin:0 0 4px}}h2{{font-size:16px;margin:28px 0 10px}}
.muted{{color:var(--muted);font-size:13px}}.card{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px;overflow-x:auto}}
.kpis{{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin-bottom:10px}}.kpis span{{display:block;color:var(--muted);font-size:12px}}.kpis b{{font-size:20px}}
.pos{{color:var(--ok)}}.neg{{color:var(--bad)}}table{{border-collapse:collapse;width:100%;font-size:13px}}th,td{{text-align:left;padding:7px 8px;border-bottom:1px solid var(--line);vertical-align:top}}
th{{color:var(--muted);font-weight:600;white-space:nowrap}}.mono{{font-family:ui-monospace,Menlo,monospace;font-size:12px}}
.tag{{padding:2px 7px;border-radius:999px;font-size:12px;font-weight:600;white-space:nowrap}}.ok{{color:var(--ok);background:color-mix(in srgb,var(--ok) 14%,transparent)}}
.alert{{border:3px solid var(--bad);background:color-mix(in srgb,var(--bad) 12%,transparent);padding:14px;margin-bottom:16px;color:var(--bad);font-size:18px}}.alert p{{font-size:14px;margin:6px 0}}.bad{{color:var(--bad);background:color-mix(in srgb,var(--bad) 14%,transparent)}}.dry{{color:var(--muted);background:color-mix(in srgb,var(--muted) 14%,transparent)}}
svg{{width:100%;height:auto}}.eq{{fill:none;stroke:var(--eq);stroke-width:2}}.g-ref{{stroke:var(--muted);stroke-dasharray:4 4}}.g-warn{{stroke:var(--warn);stroke-dasharray:4 4}}.axis{{fill:var(--muted);font-size:11px}}
</style></head><body><main>
<h1>Overnight Tilt — paper-trading agent status</h1>
<p class="muted">Moomoo x Qoder AI Trading Agent Challenge · competition paper account · built {built} from logs/ · simulated funds</p>
<h2>Now</h2><div class="card">{status}</div>
<h2>Equity</h2><div class="card">{equity_svg(points, limits)}</div>
<h2>Every cycle, including the ones that did not trade</h2><p class="muted">{tally}</p><div class="card">{table}</div>
<h2>Limits in force</h2><div class="card"><table><tbody>{limit_rows}</tbody></table></div>
<p class="muted">Each cycle: a cloud Researcher proposes an exposure, a cloud Risk auditor reads the live account and approves dollar targets, a desktop script re-computes both and stops the cycle on any mismatch, and only then a cloud Executor places paper orders. Detail for each row is in logs/cycles/.</p>
</main></body></html>"""
    out = ROOT / "dashboard"
    out.mkdir(exist_ok=True)
    (out / "index.html").write_text(page)
    print(f"wrote {out / 'index.html'} ({len(cycles)} cycles)")


if __name__ == "__main__":
    main()
