#!/usr/bin/env python3
"""Regenerate daily/watch reviews offline; never query or operate an account."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict, deque
import datetime as dt
from decimal import Decimal
import json
from pathlib import Path
import re

import yaml

if __package__:
    from .build_report_data import (ROOT, ET, PRODUCTION_TYPES, batch_fee, dedupe_orders,
                                   metric, number, parse_order, parse_positions,
                                   path_identity, quote_time, iso_time)
else:
    from build_report_data import (ROOT, ET, PRODUCTION_TYPES, batch_fee, dedupe_orders,
                                  metric, number, parse_order, parse_positions,
                                  path_identity, quote_time, iso_time)

DEFAULT_DATES = ('2026-11-20', '2026-11-23', '2026-11-24', '2026-11-25')
MARKET_SOURCE = 'evidence/task021-market-readback.json'
WATCH_SOURCE = 'evidence/task021-cloud-watch.json'
ZERO = Decimal(0)
BP = Decimal(10000)


def safe_raw(value):
    """Preserve non-finite raw evidence as text, never as a JSON numeric metric."""
    if isinstance(value, dict):
        return {key: safe_raw(item) for key, item in value.items()}
    if isinstance(value, list):
        return [safe_raw(item) for item in value]
    return str(value) if isinstance(value, float) and number(value) is None else value


def load_json(root, relative, default=None):
    path = root / relative
    return safe_raw(json.loads(path.read_text(encoding='utf-8'))) if path.is_file() else default


def date_string(value):
    text = str(value)
    if re.fullmatch(r'\d{8}', text):
        text = f'{text[:4]}-{text[4:6]}-{text[6:]}'
    try:
        return dt.date.fromisoformat(text).isoformat()
    except ValueError:
        return None


def cycle_date(cycle):
    # A stale auditor session_date must not relocate a desktop cycle to another day.
    stamp = iso_time(cycle.get('started_et')) or iso_time(cycle.get('finished_et'))
    return stamp[:10] if stamp else date_string(cycle.get('audit', {}).get('session_date'))


def actual_cycle(cycle):
    return (cycle.get('run_type') in PRODUCTION_TYPES
            and str(cycle.get('account_id', '5829859')) == '5829859'
            and not cycle.get('practice') and not cycle.get('test')
            and cycle.get('rule_id') != 'MECHANICS_TEST'
            and cycle.get('outcome') not in {'DRY_RUN', 'NO_TRADE', 'EXECUTOR_DECLINED'})


def load_cycles(root, warnings):
    ledger = []
    path = root / 'logs/decision_log.jsonl'
    if path.is_file():
        for line_no, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
            if line.strip():
                ledger.append({'source_path': 'logs/decision_log.jsonl', 'source_line': line_no,
                               'row': safe_raw(json.loads(line))})
    result = []
    for path in sorted((root / 'logs/cycles').glob('*.json')):
        cycle = safe_raw(json.loads(path.read_text(encoding='utf-8')))
        if not isinstance(cycle, dict):
            warnings.append(f'Non-object cycle ignored: {path.relative_to(root)}')
            continue
        relative = path.relative_to(root).as_posix()
        cycle['source_path'] = relative
        cycle['date'] = cycle_date(cycle)
        cycle['detail_outcome'] = cycle.get('outcome')
        cycle['ledger_rows'] = [r for r in ledger if path_identity(root, r['row'].get('detail_file')) == relative]
        cycle['corrections'] = [r for r in ledger if r['row'].get('rule_id') == 'CORRECTION'
                                and path_identity(root, r['row'].get('corrects_detail_file')) == relative]
        cycle['original_outcome'] = cycle.get('outcome_as_first_logged', cycle.get('outcome'))
        if cycle['corrections']:
            corrected = cycle['corrections'][-1]['row'].get('outcome', cycle.get('outcome'))
            # Preserve the refusal detail and the ledger NO_TRADE as different evidence.
            cycle['outcome'] = ('EXECUTOR_DECLINED' if cycle['detail_outcome'] == 'EXECUTOR_DECLINED'
                                or ('approval' in (cycle.get('execution_text', '') + ' '.join(
                                    str(r['row'].get('reason', '')) for r in cycle['corrections'])).lower()
                                    and not cycle.get('orders')) else corrected)
        cycle['_parsed_orders'] = []
        for raw in cycle.get('orders') or []:
            parsed = parse_order(raw, relative)
            if parsed:
                parsed.update(date=cycle['date'], run_type=cycle.get('run_type'),
                              started_et=cycle.get('started_et'))
                cycle['_parsed_orders'].append(parsed)
            else:
                warnings.append(f'Unparseable order in {relative}: {raw}')
        result.append(cycle)
    return sorted(result, key=lambda c: (c.get('started_et') or '', c['source_path']))


def market_evidence(root, warnings):
    snapshot = load_json(root, MARKET_SOURCE, {})
    bars, history = {}, {}
    progress = snapshot.get('session_in_progress')
    for index, readback in enumerate(snapshot.get('readbacks', [])):
        args, response = readback.get('arguments', {}), readback.get('response', {})
        if response.get('ret_code') != 0:
            continue
        data = response.get('data') or {}
        tool = readback.get('tool', '')
        prefix = f'readbacks[{index}].response.data'
        if tool.endswith('quote_history_kline'):
            if (args.get('autype') != 0 or args.get('extended_time') != 0
                    or args.get('ktype') != 2):
                warnings.append(f'Non-official benchmark shape excluded: {MARKET_SOURCE} readbacks[{index}]')
                continue
            symbol = str(args.get('symbol', '')).removeprefix('US.').upper()
            for row_index, row in enumerate(data.get('kline_list', [])):
                day = date_string(row.get('date'))
                if not day:
                    continue
                partial = (day == progress or row.get('session_in_progress') is True
                           or readback.get('session_in_progress') == day
                           or (progress is True and day == str(readback.get('received_at', ''))[:10]))
                record = {'source_path': MARKET_SOURCE, 'field': f'{prefix}.kline_list[{row_index}]',
                          'arguments': args, 'requested_at': readback.get('requested_at'),
                          'received_at': readback.get('received_at'), 'session_in_progress': partial}
                for field in ('open', 'close'):
                    value = number(row.get(field))
                    usable = value is not None and value > 0 and not (field == 'close' and partial)
                    record[field] = metric(value if usable else None,
                                           'official unadjusted regular-session daily bar',
                                           ('Session in progress; only open is usable.' if partial and field == 'close'
                                            else 'Missing, non-finite or non-positive official price.') if not usable else None)
                key = (day, symbol)
                if key in bars and any(bars[key][f]['value'] != record[f]['value'] for f in ('open', 'close')):
                    warnings.append(f'Conflicting official bars for {day} {symbol}; benchmark unavailable.')
                    for field in ('open', 'close'):
                        record[field] = metric(basis='conflicting official bar readbacks')
                bars[key] = record
        elif tool.endswith('sim_trade_history_order_list'):
            # Returned market=2 is metadata, never a replacement for request market=100.
            if str(args.get('acc_id')) != '5829859' or args.get('market') != 100:
                warnings.append('Order history excluded: competition account/request market not established.')
                continue
            for row_index, row in enumerate(data.get('orders', [])):
                key = str(row.get('order_id'))
                entry = {'source_path': MARKET_SOURCE, 'field': f'{prefix}.orders[{row_index}]',
                         'arguments': args, 'requested_at': readback.get('requested_at'),
                         'received_at': readback.get('received_at'), 'raw': row}
                if key in history and history[key]['raw'] != row:
                    entry['conflict'] = True
                    warnings.append(f'Conflicting history observations for order {key}.')
                history[key] = entry
    return bars, history, snapshot


def history_time(value):
    micros = number(value)
    if micros is None or micros != micros.to_integral_value():
        return None
    try:
        return (dt.datetime(1970, 1, 1, tzinfo=dt.timezone.utc)
                + dt.timedelta(microseconds=int(micros))).astimezone(ET).isoformat(timespec='microseconds')
    except (OverflowError, ValueError):
        return None


def enrich_order(order, bars, history, warnings):
    entry = history.get(order.get('order_id'))
    raw = entry.get('raw', {}) if entry else {}
    qty = number(order['filled_qty']['value'])
    price = number(order['fill_price']['value'])
    differences = []
    if entry:
        pairs = {'cum_qty': (qty, number(raw.get('cum_qty'))),
                 'qty': (number(order['requested_qty']['value']), number(raw.get('qty')))}
        if qty is not None and qty > 0:
            pairs['avg_fill_price'] = (price, number(raw.get('avg_fill_price')))
        differences = [field for field, (a, b) in pairs.items() if a is None or a != b]
        if str(raw.get('symbol', '')).removeprefix('US.').upper() != order['symbol']:
            differences.append('symbol')
        if str(raw.get('side')) != ('1' if order['side'] == 'BUY' else '2'):
            differences.append('side')
        expected_status = {'FILLED': '4', 'CANCELED': '5', 'CANCELLED': '5'}.get(order['status'])
        if expected_status and str(raw.get('status')) != expected_status:
            differences.append('status')
        if entry.get('conflict'):
            differences.append('conflicting_history')
    reconciled = bool(entry) and not differences
    order['history_reconciliation'] = {
        'status': 'MATCH' if reconciled else ('MISMATCH' if entry else 'UNAVAILABLE'),
        'differences': differences, 'source': entry,
        'create_time_et': history_time(raw.get('create_time')),
        'update_time_et': history_time(raw.get('update_time')),
        'basis': 'Independent saved history for acc_id=5829859, request market=100; output market=2 is metadata.'}
    if not reconciled:
        warnings.append(f"Order {order['order_id']} independent history {'mismatch: ' + ', '.join(differences) if entry else 'unavailable'}.")
    benchmark_kind = {'morning_reduce': 'open', 'evening_build': 'close'}.get(order['run_type'])
    bar = bars.get((order['date'], order['symbol']))
    benchmark = number(bar[benchmark_kind]['value']) if bar and benchmark_kind else None
    order['benchmark'] = {'kind': benchmark_kind, 'date': order['date'], 'symbol': order['symbol'],
                          'price': metric(benchmark, 'intended official open (morning) / completed close (evening)',
                                          'No usable matched official benchmark.' if benchmark is None else None),
                          'source_path': bar['source_path'] if bar else MARKET_SOURCE,
                          'field': f"{bar['field']}.{benchmark_kind}" if bar and benchmark_kind else None,
                          'requested_at': bar['requested_at'] if bar else None,
                          'received_at': bar['received_at'] if bar else None,
                          'arguments': bar['arguments'] if bar else None}
    cost = notional = bp = None
    if order['fill_valid'] and qty is not None and qty > 0 and price is not None and benchmark:
        cost = (price - benchmark) * qty * (1 if order['side'] == 'BUY' else -1)
        notional = benchmark * qty
        bp = cost / notional * BP
    reason = ('Zero-fill cancellation is a submission, not a fill or shortfall.' if qty == 0
              else 'Requires a positive finite actual fill and a usable official benchmark.')
    order['shortfall_usd'] = metric(cost, 'BUY (fill − benchmark) × qty; SELL (benchmark − fill) × qty; negative = benefit', reason if cost is None else None)
    order['shortfall_bp'] = metric(bp, 'side-adjusted cost / (benchmark × filled_qty) × 10000; excludes fees', reason if bp is None else None)
    order['benchmark_notional_usd'] = metric(notional, 'official benchmark × actual filled_qty', reason if notional is None else None)
    terminal = (order['status'] == 'FILLED' and qty == number(order['requested_qty']['value'])) or (
        order['status'] in {'CANCELED', 'CANCELLED'} and qty == 0)
    order['aggregate_valid'] = bool(order['fill_valid'] and reconciled and terminal)
    order['arithmetic'] = (f"({fmt(price, 6)} − {fmt(benchmark, 6)}) × {fmt(qty, 0)}" if order['side'] == 'BUY'
                           else f"({fmt(benchmark, 6)} − {fmt(price, 6)}) × {fmt(qty, 0)}") if cost is not None else reason
    return order


def shortfall_summary(orders, warnings, complete=True):
    positive = [o for o in orders if number(o['filled_qty']['value']) is not None and number(o['filled_qty']['value']) > 0]
    ambiguous = not complete or any(not o['aggregate_valid'] for o in orders)

    def average(selected):
        known = selected and not ambiguous and all(number(o['shortfall_usd']['value']) is not None for o in selected)
        total = sum((number(o['shortfall_usd']['value']) for o in selected), ZERO) if known else None
        notional = sum((number(o['benchmark_notional_usd']['value']) for o in selected), ZERO) if known else None
        return {'cost_usd': metric(total, 'sum of side-adjusted official-benchmark fill costs'),
                'benchmark_notional_usd': metric(notional, 'sum of actual-fill benchmark notionals'),
                'weighted_bp': metric(total / notional * BP if notional else None,
                                      'notional-weighted per-fill average; sum cost / sum benchmark notional × 10000',
                                      'Unknown account/history, partial fill or missing benchmark invalidates the aggregate.' if not known else None)}

    queues, lots, unmatched_sells = defaultdict(deque), [], []
    # Unknown/partial histories invalidate FIFO rather than manufacturing opening inventory.
    if not ambiguous:
        for order in orders:
            qty = number(order['filled_qty']['value'])
            if qty is None or qty <= 0:
                continue
            if order['side'] == 'BUY':
                queues[order['symbol']].append([order, qty])
                continue
            remaining = qty
            while remaining > 0 and queues[order['symbol']]:
                buy, available = queues[order['symbol']][0]
                matched = min(available, remaining)
                buy_bp, sell_bp = number(buy['shortfall_bp']['value']), number(order['shortfall_bp']['value'])
                entry_bench = number(buy['benchmark']['price']['value'])
                roundtrip = buy_bp + sell_bp if buy_bp is not None and sell_bp is not None else None
                lots.append({'symbol': order['symbol'], 'buy_order_id': buy['order_id'], 'sell_order_id': order['order_id'],
                             'buy_date': buy['date'], 'sell_date': order['date'],
                             'matched_qty': metric(matched, 'FIFO same-symbol actual buy/sell quantities'),
                             'buy_bp': buy['shortfall_bp'], 'sell_bp': order['shortfall_bp'],
                             'roundtrip_bp': metric(roundtrip, 'buy side-adjusted bp + sell side-adjusted bp at their intended open/close; NOT quote spread'),
                             'entry_benchmark_notional_usd': metric(entry_bench * matched if entry_bench else None, 'matched qty × matched entry official benchmark'),
                             'exceeds_5bp': roundtrip > 5 if roundtrip is not None else None})
                remaining -= matched
                queues[order['symbol']][0][1] -= matched
                if queues[order['symbol']][0][1] == 0:
                    queues[order['symbol']].popleft()
            if remaining:
                unmatched_sells.append({'symbol': order['symbol'], 'order_id': order['order_id'],
                                        'qty': metric(remaining, 'sell quantity without an archived FIFO buy; no inferred opening lot')})
    unmatched_buys = [{'symbol': symbol, 'order_id': o['order_id'], 'qty': metric(qty, 'remaining FIFO actual buy quantity')}
                      for symbol, queue in sorted(queues.items()) for o, qty in queue]
    valid_lots = bool(lots) and not ambiguous and not unmatched_sells and all(
        number(l['roundtrip_bp']['value']) is not None and number(l['entry_benchmark_notional_usd']['value']) is not None for l in lots)
    weight = sum((number(l['entry_benchmark_notional_usd']['value']) for l in lots), ZERO) if valid_lots else None
    weighted = sum((number(l['roundtrip_bp']['value']) * number(l['entry_benchmark_notional_usd']['value']) for l in lots), ZERO) / weight if weight else None
    if ambiguous:
        warnings.append('FIFO/aggregate shortfall invalidated by partial, conflicting or unavailable account/order evidence.')
    return {'scope': 'All archived competition production submissions through the last requested date; prior buys retained for FIFO; mechanics excluded.',
            'submissions': metric(len(orders), 'deduplicated archived production submissions, including zero-fill cancellations'),
            'positive_fills': metric(len(positive), 'positive actual cumulative fills'),
            'per_fill': average(positive), 'buys': average([o for o in positive if o['side'] == 'BUY']),
            'sells': average([o for o in positive if o['side'] == 'SELL']),
            'roundtrip': {'lots': lots, 'weighted_bp': metric(weighted, 'FIFO lot roundtrip bp weighted by matched entry benchmark notional',
                                                            'Requires reconciled full fills, known same-symbol entry lots and both official benchmarks.' if weighted is None else None),
                          'threshold_bp': metric(5, 'STRATEGY roundtrip survival criterion; not a fitted threshold'),
                          'exceeds_5bp': weighted > 5 if weighted is not None else None,
                          'lots_exceeding_5bp': metric(sum(l['exceeds_5bp'] is True for l in lots) if valid_lots else None, 'matched FIFO lots with cost > 5 bp'),
                          'unmatched_buys': unmatched_buys, 'unmatched_sells': unmatched_sells,
                          'unmatched_buy_qty': metric(sum((number(l['qty']['value']) for l in unmatched_buys), ZERO) if not ambiguous else None, 'sum of unmatched buy shares; symbols listed separately'),
                          'unmatched_sell_qty': metric(sum((number(l['qty']['value']) for l in unmatched_sells), ZERO) if not ambiguous else None, 'sum of unmatched sell shares; no guessed inventory')},
            'qualification': 'Negative cost is benefit. Open/close comparisons include scheduling/timing and market movement, not pure slippage; fees excluded. The Nov20 late morning fill is not a 09:30 fill. This short paper sample is not edge-survival proof.',
            'warnings': list(warnings)}


def verification_fields(cycle):
    attempts = cycle.get('verification_auditor', {}).get('attempts', [])
    for index in range(len(attempts) - 1, -1, -1):
        text = attempts[index].get('text') or ''
        fields = dict(re.findall(r'^\s*([a-z_]+):\s*(.*?)\s*$', text, re.M))
        if not attempts[index].get('error') and number(fields.get('equity')) is not None:
            return fields, f'verification_auditor.attempts[{index}].text'
    return {}, None


def endpoint(cycle, kind='post'):
    if not cycle:
        return None
    raw_fields, raw_path = verification_fields(cycle)
    verification = cycle.get('verification') or {}
    if kind == 'post' and verification.get('status') == 'MATCH' and number(verification.get('equity')) is not None:
        value, field = number(verification['equity']), 'verification.equity'
        basis = 'independent post-execution MATCH verification account mark'
        observations = raw_fields if number(raw_fields.get('equity')) == value else {}
        quote_field = f'{raw_path}:quote_ts_ms' if raw_path and observations else None
    elif kind == 'post':
        value, field = number(cycle.get('execution', {}).get('equity_after')), 'execution.equity_after'
        basis = 'executor post-batch mark; independent MATCH equity unavailable'
        observations, quote_field = {}, None
    else:
        observations = cycle.get('audit') or {}
        value, field = number(observations.get('equity')), 'audit.equity'
        basis = ('auditor pre-execution account mark' if kind == 'pre' else
                 'auditor daily-report account mark; close-associated, not exact boundary' if cycle.get('run_type') == 'daily_report' else
                 'auditor read-only HOLD account mark; partial intraday observation, not a close')
        quote_field = 'audit.quote_ts_ms'
    if value is None or value <= 0:
        return None
    positions = parse_positions(observations.get('positions'))
    cash = number(observations.get('cash'))
    valuations = sum((number(p['valuation_usd']['value']) for p in positions), ZERO) if positions is not None else None
    residual = value - cash - valuations if cash is not None and valuations is not None else None
    return {'source_path': cycle['source_path'], 'field': field, 'equity': metric(value, basis),
            'stamp': iso_time(cycle.get('finished_et')), 'basis': basis + '; finished_et proxy, actual account measurement timestamp unknown',
            'stamp_field': 'finished_et', 'quote_clock': {'field': quote_field,
                                                         'raw': metric(number(observations.get('quote_ts_ms')), 'raw auditor quote-clock association, not account measurement clock'),
                                                         'stamp': quote_time(observations.get('quote_ts_ms'))},
            'cash': metric(cash, 'associated auditor cash, if present'),
            'position_valuation_sum': metric(valuations, 'associated auditor estimated position valuations'),
            'equity_reconciliation_residual_usd': metric(residual, 'equity − cash − position valuation estimates; unallocated timing/valuation residual')}


def change(start, end, basis):
    a, b = (number(p['equity']['value']) if p else None for p in (start, end))
    return metric(b - a if a is not None and b is not None else None, basis,
                  'Required account endpoint absent; no market exposure or boundary equity invented.' if a is None or b is None else None)


def attribution(day, selected, all_cycles):
    selected = [c for c in selected if actual_cycle(c)]
    completed_reports = [c for c in all_cycles if actual_cycle(c) and c.get('run_type') == 'daily_report'
                         and c.get('outcome') == 'REPORTED' and c.get('date') and c['date'] < day]
    previous = next((p for c in reversed(completed_reports) if (p := endpoint(c, 'report'))), None)
    morning = next((c for c in reversed(selected) if c.get('run_type') == 'morning_reduce' and c.get('outcome') == 'EXECUTED'), None)
    evening = next((c for c in reversed(selected) if c.get('run_type') == 'evening_build' and c.get('outcome') == 'EXECUTED'), None)
    report = next((c for c in reversed(selected) if c.get('run_type') == 'daily_report' and c.get('outcome') == 'REPORTED'), None)
    latest_hold = next((c for c in reversed(selected) if c.get('run_type') == 'risk_check'
                        and c.get('outcome') == 'HOLD' and c.get('audit', {}).get('session_date') == day), None)
    points = {'previous_daily_report': previous, 'morning_post': endpoint(morning),
              'evening_pre': endpoint(evening, 'pre'), 'evening_post': endpoint(evening),
              'daily_report': endpoint(report, 'report'), 'latest_hold': endpoint(latest_hold, 'report')}
    baseline = next((endpoint(c, 'pre') for c in selected if c.get('audit', {}).get('positions') == 'none'), None) if previous is None else None
    return {'endpoints': points,
            'overnight_usd': change(previous, points['morning_post'], 'previous completed daily-report mark → morning selected post-execution mark; overnight-associated, not exact close/open P&L'),
            'intraday_usd': change(points['morning_post'], points['evening_post'], 'morning post-execution → evening post-build mark; includes execution interval'),
            'morning_to_evening_pre_usd': change(points['morning_post'], points['evening_pre'], 'morning post → evening pre-audit mark'),
            'evening_pre_to_post_usd': change(points['evening_pre'], points['evening_post'], 'evening pre-audit → post-build mark; costs plus mark/timing movement, NOT fees alone'),
            'post_build_to_daily_report_usd': change(points['evening_post'], points['daily_report'], 'post-build → daily-report residual account change; not assigned to a symbol'),
            'daily_report_change_usd': change(previous, points['daily_report'], 'previous completed daily-report → current daily-report equity change'),
            'partial_intraday_usd': change(points['morning_post'], points['latest_hold'] if evening is None else None, 'PARTIAL: morning post → latest dated HOLD account mark; not full intraday or final result'),
            'flat_mechanics_baseline': baseline,
            'qualification': 'Account marks and official symbol prices are not synchronous. Endpoints use finished_et proxies plus separately recorded auditor quote associations. Cash/position residuals are preserved, not assigned to sleeves. Assumes no external cash movements. Without a prior daily report overnight is NA; a flat mechanics baseline is separate and does not imply overnight market exposure.'}


def cycle_review(cycle, parsed):
    verification = cycle.get('verification') or {}
    invoked = bool(cycle.get('executor') or cycle.get('execution') or cycle.get('execution_text'))
    not_applicable = (cycle.get('run_type') == 'risk_check' and cycle.get('outcome') == 'HOLD'
                      or cycle.get('run_type') == 'daily_report' and cycle.get('outcome') == 'REPORTED') and not invoked
    flags = []
    if cycle.get('outcome') not in {'EXECUTED', 'HOLD', 'REPORTED'}:
        flags.append(f"{cycle.get('outcome')}: not a clean production execution/hold/report")
    if invoked and verification.get('status') != 'MATCH':
        flags.append('Execution verification missing or non-MATCH; not independently verified execution.')
    if not_applicable:
        applicability = 'NOT_APPLICABLE'
    elif invoked or cycle.get('outcome') == 'EXECUTED':
        applicability = 'APPLICABLE'
        if not invoked:
            flags.append('EXECUTED without executor evidence.')
    else:
        applicability = 'NOT_APPLICABLE'
    audit = cycle.get('audit') or {}
    day = cycle['date']
    if audit.get('session_date') and audit['session_date'] != day:
        flags.append(f"Stale auditor session_date {audit['session_date']} versus desktop day {day}.")
    clock = quote_time(audit.get('quote_ts_ms'))
    if clock and clock[:10] != day:
        flags.append(f'Stale quote association {clock}; no execution on this HOLD.')
    return {'source_path': cycle['source_path'], 'started_et': cycle.get('started_et'),
            'finished_et': cycle.get('finished_et'), 'run_type': cycle.get('run_type'),
            'outcome': cycle.get('outcome'), 'detail_outcome': cycle['detail_outcome'],
            'original_outcome': cycle['original_outcome'], 'reason': cycle.get('reason'),
            'verdict': cycle.get('verdict', audit.get('verdict')), 'targets': cycle.get('targets_usd', {}),
            'raw_orders': cycle.get('orders') or [], 'orders': parsed,
            'verification': {'applicability': applicability,
                             'status': 'NOT_APPLICABLE' if not_applicable else verification.get('status', 'UNAVAILABLE') if applicability == 'APPLICABLE' else 'NOT_APPLICABLE',
                             'raw': cycle.get('verification'), 'raw_auditor': cycle.get('verification_auditor'),
                             'reason': 'Read-only HOLD risk / REPORTED daily never invokes Executor; execution verification is not applicable, not failed.' if not_applicable else None},
            'executor_invoked': invoked, 'audit_quote_time_et': clock,
            'audit': audit, 'execution': cycle.get('execution'),
            'ledger_rows': cycle['ledger_rows'], 'corrections': cycle['corrections'], 'flags': flags}


def behaviour(selected, orders, tolerance):
    notes = []
    for cycle in selected:
        local = [o for o in orders if cycle['source_path'] in o['source_paths']]
        positions = parse_positions(cycle.get('audit', {}).get('positions'))
        values = {p['symbol']: number(p['valuation_usd']['value']) for p in positions or []}
        targets = cycle.get('targets_usd', {})
        for index, order in enumerate(local):
            if order['status'] in {'CANCELED', 'CANCELLED'} and number(order['filled_qty']['value']) == 0:
                replacement = next((o for o in local[index + 1:] if o['symbol'] == order['symbol'] and o['side'] == order['side']), None)
                if replacement:
                    first, second = order['history_reconciliation'], replacement['history_reconciliation']
                    cancel_time, replacement_time = first['update_time_et'], second['create_time_et']
                    gap = number((dt.datetime.fromisoformat(replacement_time) - dt.datetime.fromisoformat(cancel_time)).total_seconds()) if cancel_time and replacement_time else None
                    notes.append({'kind': 'cancel_replace', 'source_path': cycle['source_path'],
                                  'order_id': order['order_id'], 'replacement_order_id': replacement['order_id'],
                                  'requested_qty': order['requested_qty'], 'canceled_cum_qty': order['filled_qty'],
                                  'replacement_qty': replacement['requested_qty'],
                                  'created_et': first['create_time_et'], 'canceled_update_et': cancel_time,
                                  'replacement_created_et': replacement_time, 'replacement_filled_update_et': second['update_time_et'],
                                  'seconds_cancel_to_replacement': metric(gap, 'saved history replacement create_time − canceled order update_time'),
                                  'history_sources': [first['source'], second['source']],
                                  'note': 'Saved terminal history confirms zero-fill cancellation and subsequent replacement submission/fill. It does not prove all intermediate remote position reads or the precise cancel-request time.'})
            qty = number(order['filled_qty']['value'])
            if qty is None or qty <= 0:
                continue
            target, value = number(targets.get(order['symbol'])), values.get(order['symbol'])
            gap = target - value if target is not None and value is not None else None
            if cycle.get('run_type') == 'morning_reduce' and order['side'] == 'BUY':
                notes.append({'kind': 'morning_buy_rule_conflict', 'source_path': cycle['source_path'],
                              'order_id': order['order_id'], 'qty': order['filled_qty'],
                              'target_usd': metric(target, 'approved target'), 'audit_valuation_usd': metric(value, 'auditor position estimate'),
                              'difference_usd': metric(gap, 'approved target − auditor position valuation'),
                              'tolerance_usd': metric(tolerance, 'risk_limits.yaml core.rebalance_tolerance_usd'),
                              'exceeds_tolerance': gap > tolerance if gap is not None and tolerance is not None else None,
                              'sell_order_ids_before_buy': [o['order_id'] for o in local[:index] if o['side'] == 'SELL' and number(o['filled_qty']['value']) and number(o['filled_qty']['value']) > 0],
                              'note': 'Morning target rebalance/difference rule supports a buy above tolerance, and sells precede it. agents/executor.md:16,22 explicitly sizes from current differences, but :33 says “Never increase a size”. This written inconsistency is preserved, not silently resolved; actual remote reasoning remains unverified.'})
            if order['symbol'] not in cycle.get('planned_changes_usd', {}) and cycle.get('planned_changes_usd') is not None:
                notes.append({'kind': 'outside_desktop_plan', 'source_path': cycle['source_path'],
                              'order_id': order['order_id'], 'side': order['side'], 'qty': order['filled_qty'],
                              'planned_symbols': sorted(cycle['planned_changes_usd']),
                              'audit_excess_usd': metric(-gap if gap is not None else None, 'auditor valuation − approved target'),
                              'tolerance_usd': metric(tolerance, 'risk_limits.yaml core.rebalance_tolerance_usd'),
                              'audit_gap_below_tolerance': abs(gap) < tolerance if gap is not None and tolerance is not None else None,
                              'note': 'Actual symbol submission absent from desktop planned_changes. '
                                      + ('Recorded audit gap is below tolerance; ' if gap is not None and tolerance is not None and abs(gap) < tolerance else 'Audit gap is not established as below tolerance; ')
                                      + 'Executor fresh valuations could differ. Remote reason is unverified; do not infer an approved plan change from MATCH holdings alone.'})
            if cycle['date'] == '2026-11-20' and cycle.get('run_type') == 'morning_reduce':
                notes.append({'kind': 'late_open_benchmark', 'source_path': cycle['source_path'], 'order_id': order['order_id'],
                              'fill_update_et': order['history_reconciliation']['update_time_et'],
                              'note': 'Late 11:41-associated fill compared with official 09:30 open includes timing/market movement, not pure slippage.'})
        if cycle.get('outcome') == 'NO_TRADE' and 'window' in str(cycle.get('reason')):
            notes.append({'kind': 'clock_rejection', 'source_path': cycle['source_path'], 'started_et': cycle.get('started_et'), 'note': cycle['reason']})
        audit = cycle.get('audit') or {}
        if audit.get('session_date') and audit['session_date'] != cycle['date']:
            notes.append({'kind': 'stale_quote', 'source_path': cycle['source_path'], 'started_et': cycle.get('started_et'),
                          'session_date': audit['session_date'], 'quote_time_et': quote_time(audit.get('quote_ts_ms')),
                          'note': 'Dated stale quote association retained; this risk HOLD had no Executor and is not a failed execution.'})
    return notes


def cloud_watch(root):
    snapshot = load_json(root, WATCH_SOURCE, {})
    reason = snapshot.get('run_discovery', {}).get('missing_capability', 'Saved cloud run inventory unavailable.')
    return {'source_path': WATCH_SOURCE, 'status': snapshot.get('status', 'UNAVAILABLE'),
            'observed_at_et': snapshot.get('generated_at_et'),
            'period': snapshot.get('scope', {}).get('requested_period'),
            'period_boundary': snapshot.get('scope', {}).get('period_boundary'),
            'schedules': [{key: s.get(key) for key in ('id', 'name', 'identity_id', 'template_id', 'environment_id',
                                                       'status', 'enabled', 'enabled_note', 'created_at', 'updated_at', 'cadence')}
                          for s in snapshot.get('schedules', [])],
            'counts': {key: metric(basis='actual cloud schedule-run inventory', reason=reason) for key in ('fired', 'finished', 'failed', 'stalled')},
            'runs': None, 'comparisons': None, 'comparison_count': metric(basis='cloud/desktop timestamped equity pairs', reason='No actual cloud run timestamps/equity; unavailable, not zero.'),
            'credits': metric(basis='actual cloud credit usage/cost', reason=snapshot.get('credits', {}).get('reason', 'Credit usage unavailable, not zero.')),
            'limitations': ['Saved snapshot: ' + note for note in snapshot.get('failures_and_limitations', [])] + [
                'Generated offline from the saved snapshot; no network calls. Schedule IDs, created_at and updated_at are metadata, not runs. Active is not enabled=true or reliability proof. No cloud run token or desktop Session ID is used as a schedule-run ID.'],
            'run_discovery_reason': reason}


def build_data(root=ROOT, dates=None):
    root = Path(root).resolve()
    requested = list(dict.fromkeys(dates or DEFAULT_DATES))
    if any(date_string(day) != day for day in requested):
        raise ValueError('Dates must be ISO YYYY-MM-DD.')
    requested.sort()
    warnings = []
    cycles = load_cycles(root, warnings)
    bars, history, market = market_evidence(root, warnings)
    limits_path = root / 'risk_limits.yaml'
    limits = yaml.safe_load(limits_path.read_text(encoding='utf-8')) if limits_path.is_file() else {}
    tolerance = number((limits or {}).get('core', {}).get('rebalance_tolerance_usd'))
    counted = [c for c in cycles if actual_cycle(c) and c.get('date') and c['date'] <= requested[-1]]
    all_raw = [o for c in counted for o in c['_parsed_orders']]
    ids = Counter(o['order_id'] for o in all_raw if o['order_id'])
    repeated = {key for key, count in ids.items() if count > 1 and len({o['source_paths'][0] for o in all_raw if o['order_id'] == key}) > 1}
    orders = [enrich_order(o, bars, history, warnings) for o in dedupe_orders(all_raw, warnings)]
    # Preserve execution-line order inside a batch (sells first), not numerical ID order.
    orders.sort(key=lambda o: (o.get('started_et') or '', o['source_paths'][0]))
    watch, days = cloud_watch(root), []
    for day in requested:
        selected = [c for c in cycles if c.get('date') == day]
        local = [o for o in orders if o['date'] == day]
        fees = []
        for cycle in selected:
            if not actual_cycle(cycle) or not cycle.get('orders'):
                continue
            parsed = dedupe_orders(cycle['_parsed_orders'], warnings)
            fees.append({'source_path': cycle['source_path'],
                         'estimate_usd': batch_fee(cycle, parsed, len(cycle.get('orders') or []), repeated)})
        values = [number(f['estimate_usd']['value']) for f in fees]
        fee_sum = sum(values, ZERO) if values and all(v is not None for v in values) else None
        attr = attribution(day, selected, cycles)
        full = attr['endpoints']['daily_report'] is not None and attr['endpoints']['evening_post'] is not None
        days.append({'date': day, 'coverage': {'status': 'COMPLETE_RECORDED_SESSION' if full else 'PARTIAL' if selected else 'NO_CYCLES',
                                             'latest_cycle_finished_et': selected[-1].get('finished_et') if selected else None,
                                             'session_in_progress': market.get('session_in_progress') == day,
                                             'note': 'Through the latest recorded cycle only; not final settlement or an exact market-close account snapshot.'},
                     'cycles': [cycle_review(c, [o for o in local if c['source_path'] in o['source_paths']]) for c in selected],
                     'attribution': attr, 'orders': local,
                     'fees': {'batches': fees, 'total_estimate_usd': metric(fee_sum, 'sum of full COMPLETE-batch cash-reconciliation estimates; not fee API',
                                                                        'Unknown batch cash/fills invalidates daily fee sum.' if fee_sum is None else 'Assumes no other cash movements or remaining reservations; fee components unknown.'),
                              'cloud_credits': watch['credits']},
                     'behaviour': behaviour(selected, local, tolerance)})
    complete = all(len(c.get('orders') or []) == len(c['_parsed_orders']) for c in counted)
    return {'dates': days, 'shortfall_summary': shortfall_summary(orders, warnings, complete), 'cloud_watch': watch}


def fmt(value, places=3):
    if isinstance(value, dict):
        value = value.get('value')
    num = number(value)
    return f'{num:,.{places}f}' if num is not None else 'NA'


def block(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2)


def daily_markdown(day, summary):
    lines = [f"# Daily operations review — {day['date']}", '',
             f"Coverage: **{day['coverage']['status']}** through {day['coverage']['latest_cycle_finished_et'] or 'NA'}. " + day['coverage']['note'],
             '', '## Every desktop cycle', '']
    for cycle in day['cycles']:
        lines += [f"### {cycle['started_et']} — {cycle['run_type']} / {cycle['outcome']}",
                  f"Source: `{cycle['source_path']}`; finished {cycle['finished_et']}; verdict {cycle['verdict'] or 'NA'}; targets `{json.dumps(cycle['targets'])}`.",
                  f"Reason: {cycle['reason'] or 'NA'}. Verification: **{cycle['verification']['status']}** ({cycle['verification']['applicability']}); Executor invoked: {cycle['executor_invoked']}."]
        if cycle['verification']['reason']:
            lines.append(cycle['verification']['reason'])
        lines.extend(f'Flag: {flag}' for flag in cycle['flags'])
        if cycle['corrections']:
            lines += [f"Original outcome: {cycle['original_outcome']}; retained detail outcome: {cycle['detail_outcome']}. Correction rows, not additional cycles/fills:",
                      '```json', block(cycle['corrections']), '```']
        lines += ['Raw orders:', '```text', '\n'.join(cycle['raw_orders']) or '(none)', '```',
                  'Execution/verification readback:', '```json', block({'execution': cycle['execution'], 'verification': cycle['verification']['raw'],
                                                                       'verification_auditor': cycle['verification']['raw_auditor']}), '```', '']
    attr = day['attribution']
    lines += ['## Account-reading attribution', '', attr['qualification'], '', '| Leg | USD change | Basis |', '|---|---:|---|']
    for key in ('overnight_usd', 'intraday_usd', 'morning_to_evening_pre_usd', 'evening_pre_to_post_usd',
                'post_build_to_daily_report_usd', 'daily_report_change_usd', 'partial_intraday_usd'):
        m = attr[key]
        lines.append(f"| {key} | {fmt(m)} | {m['basis']} {'— ' + m['reason'] if m['reason'] else ''} |")
    lines += ['', 'Exact endpoint provenance (quote association is not an account measurement timestamp):', '```json', block(attr['endpoints']), '```']
    if attr['flat_mechanics_baseline']:
        lines += ['Separate flat mechanics/pretrade baseline, NOT overnight exposure:', '```json', block(attr['flat_mechanics_baseline']), '```']
    lines += ['', '## Official-open/close implementation shortfall', '', summary['qualification'], '',
              '| Order | Symbol / side | Actual qty | Actual price | Official benchmark | Cost USD | Cost bp | History |', '|---|---|---:|---:|---|---:|---:|---|']
    for o in day['orders']:
        lines.append(f"| {o['order_id']} ({o['status']}) | {o['symbol']} {o['side']} | {fmt(o['filled_qty'], 0)} | {fmt(o['fill_price'], 6)} | {o['benchmark']['kind']} {fmt(o['benchmark']['price'], 6)} | {fmt(o['shortfall_usd'])} | {fmt(o['shortfall_bp'])} | {o['history_reconciliation']['status']} |")
    lines.append('')
    for o in day['orders']:
        if number(o['filled_qty']['value']) == 0:
            lines.append(f"Order {o['order_id']}: zero-fill submission, no fill cost or bp calculation.")
        else:
            lines.append(f"Arithmetic {o['order_id']}: {o['arithmetic']} = {fmt(o['shortfall_usd'])} USD; bp = cost / ({fmt(o['benchmark']['price'], 6)} × {fmt(o['filled_qty'], 0)}) × 10000 = {fmt(o['shortfall_bp'])}.")
        lines.append(f"Benchmark `{o['benchmark']['source_path']}:{o['benchmark']['field']}`; requested {o['benchmark']['requested_at']}, received {o['benchmark']['received_at']}.")
        if o['history_reconciliation']['status'] != 'MATCH':
            lines += ['Warning: independent history mismatch/unavailable.', '```json', block(o['history_reconciliation']), '```']
        lines.append('')
    lines += ['', 'Archive-to-date notional-weighted averages (not an unweighted average or quote spread):',
              f"Per-fill: {fmt(summary['per_fill']['weighted_bp'])} bp / {fmt(summary['per_fill']['cost_usd'])} USD. Buy: {fmt(summary['buys']['weighted_bp'])} bp; sell: {fmt(summary['sells']['weighted_bp'])} bp.",
              f"FIFO roundtrip weighted by matched entry benchmark notional: {fmt(summary['roundtrip']['weighted_bp'])} bp; criterion > {fmt(summary['roundtrip']['threshold_bp'], 0)} bp; aggregate exceeds: {summary['roundtrip']['exceeds_5bp']}.",
              '', '| FIFO buy → sell | Symbol | Matched qty | Buy bp | Sell bp | Sum bp | Entry benchmark notional USD | >5 bp |', '|---|---|---:|---:|---:|---:|---:|---|']
    for lot in summary['roundtrip']['lots']:
        lines.append(f"| {lot['buy_order_id']} → {lot['sell_order_id']} | {lot['symbol']} | {fmt(lot['matched_qty'], 0)} | {fmt(lot['buy_bp'])} | {fmt(lot['sell_bp'])} | {fmt(lot['roundtrip_bp'])} | {fmt(lot['entry_benchmark_notional_usd'])} | {lot['exceeds_5bp']} |")
    lines += ['Unmatched quantities (no opening inventory guessed):', '```json', block({key: summary['roundtrip'][key] for key in ('unmatched_buys', 'unmatched_sells', 'unmatched_buy_qty', 'unmatched_sell_qty')}), '```',
              '', '## Costs', f"Estimated daily fees: {fmt(day['fees']['total_estimate_usd'])} USD. Cloud credits: {fmt(day['fees']['cloud_credits'])} (unavailable, not zero).", '```json', block(day['fees']), '```',
              '', '## Executor behaviour and operational caveats', '```json', block(day['behaviour']), '```',
              '', '## Reconciliation warnings', *[f'- {w}' for w in summary['warnings']], '']
    return '\n'.join(lines)


def watch_markdown(watch):
    lines = ['# Cloud-watch review — TASK021 limited snapshot', '',
             f"Source: `{watch['source_path']}`; saved observation {watch['observed_at_et']}; status **{watch['status']}**.",
             f"Requested review period: {watch['period'] or 'NA'}; boundary {watch['period_boundary'] or 'NA'}.",
             'Generated offline. No new cloud calls, run discovery bypass, schedule mutations or orders.', '',
             '| Schedule | Actual ID | Saved status | Created / updated metadata (UTC) | Cadence (local documentation only) |', '|---|---|---|---|---|']
    for s in watch['schedules']:
        lines.append(f"| {s['name']} | `{s['id']}` | {s['status']}; enabled={s['enabled']} | {s['created_at']} / {s['updated_at']} | {(s.get('cadence') or {}).get('reported', 'NA')} |")
    lines += ['', 'Actual resource IDs/bindings (metadata, not run IDs):', '```json', block(watch['schedules']), '```', '',
              '| Actual run metric | Value |', '|---|---|', *[f'| {key} | NA (null; not zero) |' for key in watch['counts']],
              '| credits | NA (null; not zero) |', '| cloud/desktop comparison count | NA (null; not zero) |', '',
              watch['run_discovery_reason'],
              'No run equity/timestamp comparisons can be made; agreement and disagreement are both unverified. No accessible failure evidence does not mean no failures or stalls.', '',
              '## Limitations', *[f'- {note}' for note in watch['limitations']], '']
    return '\n'.join(lines)


def build(root=ROOT, dates=None):
    root = Path(root).resolve()
    data = build_data(root, dates)
    output = root / 'reviews'
    output.mkdir(exist_ok=True)
    # Each historical review gets its own as-of summary, avoiding future-lot leakage.
    for day in data['dates']:
        summary = build_data(root, [day['date']])['shortfall_summary']
        (output / f"{day['date']}.md").write_text(daily_markdown(day, summary), encoding='utf-8')
    (output / 'cloud-watch.md').write_text(watch_markdown(data['cloud_watch']), encoding='utf-8')
    (output / 'daily-review.json').write_text(json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2) + '\n', encoding='utf-8')
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT, help='offline evidence root; writes only ROOT/reviews/')
    parser.add_argument('--date', type=lambda value: dt.date.fromisoformat(value).isoformat(), help='one YYYY-MM-DD date; default: four TASK021 dates')
    args = parser.parse_args()
    data = build(args.root, [args.date] if args.date else None)
    print(f"Built {len(data['dates'])} daily reviews, cloud-watch.md and daily-review.json in {args.root.resolve() / 'reviews'}")


if __name__ == '__main__':
    main()
