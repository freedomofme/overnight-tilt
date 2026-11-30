"""TASK021 offline regression tests; all input/output mutations use temporary roots."""
from decimal import Decimal
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import build_daily_review as review


def write_json(root, relative, value):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding='utf-8')


def order(side='BUY', symbol='QQQ', qty=10, price=101, order_id='buy', status='FILLED', filled=None):
    filled = qty if filled is None else filled
    return f'order: {symbol} {side} qty={qty} limit={price} status={status} filled_qty={filled} fill_price={price} order_id={order_id}'


def cycle(day, run_type='morning_reduce', orders=None, before=10000, after=10010, cash=10000, cash_after=8990, outcome='EXECUTED', **extra):
    stamp = '09:35:00' if run_type == 'morning_reduce' else '15:40:00'
    result = {'started_et': f'{day}T{stamp}-05:00', 'finished_et': f'{day}T{stamp}-05:00',
              'run_type': run_type, 'outcome': outcome, 'audit': {'session_date': day, 'verdict': 'APPROVE',
              'equity': str(before), 'cash': str(cash), 'positions': 'none'}, 'targets_usd': {'QQQ': 1000},
              'orders': orders or []}
    if outcome == 'EXECUTED':
        result['execution'] = {'batch_status': 'COMPLETE', 'equity_after': str(after), 'cash_after': str(cash_after)}
    result.update(extra)
    return result


class DailyReviewTests(unittest.TestCase):
    def fixture(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root / 'logs/cycles').mkdir(parents=True)
        (root / 'evidence').mkdir()
        (root / 'logs/decision_log.jsonl').write_text('')
        (root / 'risk_limits.yaml').write_text('core:\n  rebalance_tolerance_usd: 1500\n')
        write_json(root, review.MARKET_SOURCE, {'readbacks': []})
        write_json(root, review.WATCH_SOURCE, {'status': 'INCOMPLETE_RUN_EVIDENCE', 'schedules': [
            {'id': 'sched_real', 'status': 'active', 'enabled': None, 'updated_at': '2026-11-25T10:00:00Z'}],
            'run_discovery': {'counts': {'fired': None}, 'missing_capability': 'qca CLI lacks listing'},
            'credits': {'cost': None, 'reason': 'unavailable'}})
        return root

    def save_cycle(self, root, value, name=None):
        relative = f"logs/cycles/{name or value['started_et'][:10] + '_' + value['run_type']}.json"
        write_json(root, relative, value)
        return relative

    def bars(self, root, rows, partial=None, **arguments):
        snapshot = json.loads((root / review.MARKET_SOURCE).read_text())
        if partial:
            snapshot['session_in_progress'] = partial
        by_symbol = {}
        for day, symbol, opened, closed in rows:
            by_symbol.setdefault(symbol, []).append({'date': day.replace('-', ''), 'open': opened, 'close': closed})
        for symbol, bars in by_symbol.items():
            snapshot['readbacks'].append({'tool': 'mcp__moomoo__quote_history_kline',
                'arguments': {'autype': 0, 'ktype': 2, 'extended_time': 0, 'symbol': 'US.' + symbol, **arguments},
                'requested_at': '2026-11-25T15:00:00Z', 'received_at': '2026-11-25T15:00:01Z',
                'response': {'ret_code': 0, 'data': {'kline_list': bars}}})
        write_json(root, review.MARKET_SOURCE, snapshot)

    def history(self, root, lines, acc_id='5829859', market=100):
        snapshot = json.loads((root / review.MARKET_SOURCE).read_text())
        rows = []
        for line in lines:
            o = review.parse_order(line, 'fixture')
            rows.append({'order_id': o['order_id'], 'symbol': o['symbol'], 'side': 1 if o['side'] == 'BUY' else 2,
                         'qty': str(o['requested_qty']['value']), 'cum_qty': str(o['filled_qty']['value']),
                         'avg_fill_price': str(o['fill_price']['value'] or 0), 'status': 5 if o['status'] == 'CANCELED' else 4,
                         'market': 2, 'create_time': '1795617367000000', 'update_time': '1795617369000000'})
        snapshot['readbacks'].append({'tool': 'mcp__moomoo__sim_trade_history_order_list',
            'arguments': {'acc_id': acc_id, 'market': market},
            'response': {'ret_code': 0, 'data': {'orders': rows}}})
        write_json(root, review.MARKET_SOURCE, snapshot)
        return rows

    def data(self, root, *dates):
        return review.build_data(root, list(dates) or ['2026-11-20'])

    def test_schema_exact_top_and_daily_keys(self):
        data = self.data(self.fixture())
        self.assertEqual({'dates', 'shortfall_summary', 'cloud_watch'}, set(data))
        self.assertEqual({'date', 'coverage', 'cycles', 'attribution', 'orders', 'fees', 'behaviour'}, set(data['dates'][0]))
        self.assertEqual('NO_CYCLES', data['dates'][0]['coverage']['status'])

    def test_finite_numbers_and_missing_close_are_unavailable(self):
        for invalid in ('NaN', 'Infinity', '-Infinity', None, 0, -1):
            with self.subTest(invalid=invalid):
                root = self.fixture()
                line = order()
                self.save_cycle(root, cycle('2026-11-20', 'evening_build', [line]))
                self.history(root, [line])
                self.bars(root, [('2026-11-20', 'QQQ', 100, invalid)])
                data = self.data(root)
                self.assertIsNone(data['dates'][0]['orders'][0]['shortfall_bp']['value'])
                self.assertIsNone(data['shortfall_summary']['per_fill']['weighted_bp']['value'])
                json.dumps(data, allow_nan=False)

    def test_nonfinite_fill_price_invalidates_fifo(self):
        root = self.fixture()
        line = order(price='NaN')
        self.save_cycle(root, cycle('2026-11-20', orders=[line]))
        self.bars(root, [('2026-11-20', 'QQQ', 100, 100)])
        data = self.data(root)
        self.assertIsNone(data['dates'][0]['orders'][0]['shortfall_usd']['value'])
        self.assertIsNone(data['shortfall_summary']['roundtrip']['weighted_bp']['value'])

    def test_partial_day_only_open_usable(self):
        root = self.fixture()
        buy, sell = order(order_id='open'), order('SELL', order_id='close')
        self.save_cycle(root, cycle('2026-11-25', orders=[buy]))
        self.save_cycle(root, cycle('2026-11-25', 'evening_build', [sell]))
        self.history(root, [buy, sell])
        self.bars(root, [('2026-11-25', 'QQQ', 100, 200)], partial='2026-11-25')
        data = self.data(root, '2026-11-25')
        self.assertEqual(100, data['dates'][0]['orders'][0]['shortfall_bp']['value'])
        self.assertIsNone(data['dates'][0]['orders'][1]['shortfall_bp']['value'])
        self.assertIsNone(data['shortfall_summary']['roundtrip']['weighted_bp']['value'])

    def test_adjusted_and_extended_bars_not_benchmarks(self):
        root = self.fixture()
        self.save_cycle(root, cycle('2026-11-20', orders=[order()]))
        self.bars(root, [('2026-11-20', 'QQQ', 100, 100)], autype=1)
        self.bars(root, [('2026-11-20', 'QQQ', 100, 100)], extended_time=1)
        self.assertIsNone(self.data(root)['dates'][0]['orders'][0]['benchmark']['price']['value'])

    def test_buy_sell_signs_and_notional_weighted_average(self):
        root = self.fixture()
        buy, sell = order(qty=2), order('SELL', qty=1, price=98, order_id='sell')
        self.save_cycle(root, cycle('2026-11-20', orders=[buy]))
        self.save_cycle(root, cycle('2026-11-20', 'evening_build', [sell]))
        self.history(root, [buy, sell])
        self.bars(root, [('2026-11-20', 'QQQ', 100, 100)])
        data = self.data(root)
        self.assertEqual([2, 2], [o['shortfall_usd']['value'] for o in data['dates'][0]['orders']])
        self.assertAlmostEqual(float(Decimal(4) / Decimal(300) * review.BP), data['shortfall_summary']['per_fill']['weighted_bp']['value'])
        self.assertEqual(100 + 200, data['shortfall_summary']['roundtrip']['weighted_bp']['value'])
        self.assertTrue(data['shortfall_summary']['roundtrip']['exceeds_5bp'])

    def test_negative_cost_is_benefit_both_sides(self):
        root = self.fixture()
        buy, sell = order(price=99), order('SELL', price=101, order_id='sell')
        self.save_cycle(root, cycle('2026-11-20', orders=[buy]))
        self.save_cycle(root, cycle('2026-11-20', 'evening_build', [sell]))
        self.history(root, [buy, sell])
        self.bars(root, [('2026-11-20', 'QQQ', 100, 100)])
        data = self.data(root)
        self.assertEqual([-10, -10], [o['shortfall_usd']['value'] for o in data['dates'][0]['orders']])
        self.assertEqual(-200, data['shortfall_summary']['roundtrip']['weighted_bp']['value'])
        self.assertFalse(data['shortfall_summary']['roundtrip']['exceeds_5bp'])

    def test_fifo_matches_multiple_lots_entry_notional_weighting(self):
        root = self.fixture()
        a, b, s = order(qty=2, price=101), order(qty=4, price=204, order_id='b'), order('SELL', qty=5, price=297, order_id='s')
        self.save_cycle(root, cycle('2026-11-20', orders=[a]))
        self.save_cycle(root, cycle('2026-11-23', orders=[b]))
        self.save_cycle(root, cycle('2026-11-24', 'evening_build', [s]))
        self.history(root, [a, b, s])
        self.bars(root, [('2026-11-20', 'QQQ', 100, 100), ('2026-11-23', 'QQQ', 200, 200), ('2026-11-24', 'QQQ', 300, 300)])
        data = self.data(root, '2026-11-24')
        lots = data['shortfall_summary']['roundtrip']['lots']
        self.assertEqual([2, 3], [l['matched_qty']['value'] for l in lots])
        self.assertEqual([200, 600], [l['entry_benchmark_notional_usd']['value'] for l in lots])
        self.assertEqual((200 * 200 + 300 * 600) / (200 + 600), data['shortfall_summary']['roundtrip']['weighted_bp']['value'])
        self.assertEqual(1, data['shortfall_summary']['roundtrip']['unmatched_buy_qty']['value'])
        self.assertEqual('2026-11-24', data['dates'][0]['date'])

    def test_unknown_account_history_and_partial_fill_invalidate(self):
        for kwargs in ({'acc_id': 'other'}, {'market': 2}, {}):
            root = self.fixture()
            line = order(status='PARTIAL', filled=5) if not kwargs else order()
            self.save_cycle(root, cycle('2026-11-20', orders=[line]))
            self.history(root, [line], **kwargs)
            self.bars(root, [('2026-11-20', 'QQQ', 100, 100)])
            data = self.data(root)
            self.assertIsNone(data['shortfall_summary']['roundtrip']['weighted_bp']['value'])
            self.assertIsNone(data['shortfall_summary']['roundtrip']['unmatched_buy_qty']['value'])
            self.assertIsNone(data['shortfall_summary']['per_fill']['weighted_bp']['value'])

    def test_history_mismatch_warned_not_overwritten(self):
        root = self.fixture()
        line = order()
        self.save_cycle(root, cycle('2026-11-20', orders=[line]))
        self.history(root, [order(price=102)])
        self.bars(root, [('2026-11-20', 'QQQ', 100, 100)])
        data = self.data(root)
        result = data['dates'][0]['orders'][0]
        self.assertEqual('MISMATCH', result['history_reconciliation']['status'])
        self.assertEqual(101, result['fill_price']['value'])
        self.assertTrue(any('mismatch' in w for w in data['shortfall_summary']['warnings']))

    def test_zero_cancel_no_shortfall_and_submission_counts(self):
        root = self.fixture()
        cancel, filled = order(qty=11, price=0, status='CANCELED', filled=0, order_id='cancel'), order()
        self.save_cycle(root, cycle('2026-11-20', orders=[cancel, filled]))
        self.history(root, [cancel, filled])
        self.bars(root, [('2026-11-20', 'QQQ', 100, 100)])
        data = self.data(root)
        self.assertEqual(2, data['shortfall_summary']['submissions']['value'])
        self.assertEqual(1, data['shortfall_summary']['positive_fills']['value'])
        self.assertIsNone(data['dates'][0]['orders'][0]['shortfall_usd']['value'])
        self.assertEqual(100, data['shortfall_summary']['per_fill']['weighted_bp']['value'])

    def test_cash_fee_arithmetic_and_partial_unknown(self):
        root = self.fixture()
        line = order(qty=10)
        self.save_cycle(root, cycle('2026-11-20', orders=[line], cash_after=8988))
        data = self.data(root)
        self.assertEqual(2, data['dates'][0]['fees']['total_estimate_usd']['value'])
        path = root / 'logs/cycles/2026-11-20_morning_reduce.json'
        value = json.loads(path.read_text())
        value['execution']['batch_status'] = 'STOPPED_UNFILLED'
        write_json(root, path.relative_to(root), value)
        self.assertIsNone(self.data(root)['dates'][0]['fees']['total_estimate_usd']['value'])

    def test_complete_batch_cancel_fee_uses_shared_helper(self):
        # The caller maintains shared batch_fee's terminal zero-fill cancellation support.
        root = self.fixture()
        lines = [order(qty=11, price=0, status='CANCELED', filled=0, order_id='cancel'), order()]
        self.save_cycle(root, cycle('2026-11-20', orders=lines, cash_after=8988))
        result = self.data(root)['dates'][0]['fees']['batches'][0]['estimate_usd']
        parsed = [review.parse_order(line, 'fixture') for line in lines]
        expected = review.batch_fee(cycle('2026-11-20', orders=lines, cash_after=8988), parsed, 2, set())
        self.assertEqual(expected, result)
        # Terminal zero-fill cancellation contributes zero flow, not another filled order.
        self.assertEqual(2, result['value'])

    def test_corrections_identity_preserves_declined_and_no_trade(self):
        root = self.fixture()
        declined = cycle('2026-11-20', outcome='EXECUTOR_DECLINED', outcome_as_first_logged='EXECUTED')
        declined['cycle_id'] = 'same'
        identity = self.save_cycle(root, declined, 'declined.json')
        actual = cycle('2026-11-20', orders=[order()], cycle_id='same')
        self.save_cycle(root, actual, 'actual.json')
        rows = [{'outcome': 'EXECUTED', 'detail_file': str(root / identity)},
                {'rule_id': 'CORRECTION', 'outcome': 'NO_TRADE', 'corrects_detail_file': str(root / identity), 'reason': 'approval missing'}]
        (root / 'logs/decision_log.jsonl').write_text('\n'.join(json.dumps(r) for r in rows))
        data = self.data(root)
        self.assertEqual(2, len(data['dates'][0]['cycles']))
        result = next(c for c in data['dates'][0]['cycles'] if c['source_path'] == identity)
        self.assertEqual('EXECUTOR_DECLINED', result['outcome'])
        self.assertEqual('NO_TRADE', result['corrections'][0]['row']['outcome'])
        self.assertEqual(1, data['shortfall_summary']['submissions']['value'])

    def test_dry_run_and_no_trade_never_count_fills(self):
        root = self.fixture()
        for kind in ('DRY_RUN', 'NO_TRADE', 'EXECUTOR_DECLINED'):
            self.save_cycle(root, cycle('2026-11-20', outcome=kind, orders=[order()]), kind + '.json')
        data = self.data(root)
        self.assertEqual(3, len(data['dates'][0]['cycles']))
        self.assertEqual(0, data['shortfall_summary']['submissions']['value'])
        self.assertTrue(all(c['flags'] for c in data['dates'][0]['cycles']))

    def test_readonly_hold_report_verification_not_applicable_not_failed(self):
        root = self.fixture()
        for kind, outcome in (('risk_check', 'HOLD'), ('daily_report', 'REPORTED')):
            self.save_cycle(root, cycle('2026-11-20', kind, outcome=outcome))
        cycles = self.data(root)['dates'][0]['cycles']
        self.assertTrue(all(c['verification']['status'] == 'NOT_APPLICABLE' for c in cycles))
        self.assertTrue(all(not c['flags'] and not c['executor_invoked'] for c in cycles))

    def test_missing_or_mismatch_execution_verification_flagged(self):
        root = self.fixture()
        self.save_cycle(root, cycle('2026-11-20', orders=[order()]))
        self.assertTrue(any('verification missing' in f for f in self.data(root)['dates'][0]['cycles'][0]['flags']))
        self.save_cycle(root, cycle('2026-11-20', orders=[order()], verification={'status': 'MISMATCH', 'equity': 50}))
        self.assertTrue(any('non-MATCH' in f for f in self.data(root)['dates'][0]['cycles'][0]['flags']))

    def test_attribution_previous_report_match_preferred_and_residual(self):
        root = self.fixture()
        self.save_cycle(root, cycle('2026-11-20', 'daily_report', before=10000, outcome='REPORTED'))
        morning = cycle('2026-11-23', after=10500, verification={'status': 'MATCH', 'equity': 10600},
            verification_auditor={'attempts': [{'text': 'equity: 10600\ncash: 9600\npositions: QQQ 10 sh 990 usd\nquote_ts_ms: 1795444320000'}]})
        morning_path = self.save_cycle(root, morning)
        self.save_cycle(root, cycle('2026-11-23', 'evening_build', before=10700, after=10750))
        self.save_cycle(root, cycle('2026-11-23', 'daily_report', before=10800, outcome='REPORTED'))
        attr = self.data(root, '2026-11-23')['dates'][0]['attribution']
        self.assertEqual([600, 150, 100, 50, 50, 800], [attr[k]['value'] for k in ('overnight_usd', 'intraday_usd',
            'morning_to_evening_pre_usd', 'evening_pre_to_post_usd', 'post_build_to_daily_report_usd', 'daily_report_change_usd')])
        point = attr['endpoints']['morning_post']
        self.assertEqual(morning_path, point['source_path'])
        self.assertEqual('verification.equity', point['field'])
        self.assertIn('proxy', point['basis'])
        self.assertEqual(10, point['equity_reconciliation_residual_usd']['value'])
        self.assertEqual(1795444320000, point['quote_clock']['raw']['value'])
        self.assertIn('attempts[0].text', point['quote_clock']['field'])

    def test_first_day_overnight_na_flat_baseline_not_exposure(self):
        root = self.fixture()
        self.save_cycle(root, cycle('2026-11-20'))
        attr = self.data(root)['dates'][0]['attribution']
        self.assertIsNone(attr['overnight_usd']['value'])
        self.assertEqual(10000, attr['flat_mechanics_baseline']['equity']['value'])

    def test_partial_intraday_latest_hold_not_full_day(self):
        root = self.fixture()
        self.save_cycle(root, cycle('2026-11-25', after=10020))
        self.save_cycle(root, cycle('2026-11-25', 'risk_check', before=10030, outcome='HOLD'))
        result = self.data(root, '2026-11-25')['dates'][0]
        self.assertEqual('PARTIAL', result['coverage']['status'])
        self.assertEqual(10, result['attribution']['partial_intraday_usd']['value'])
        self.assertIsNone(result['attribution']['intraday_usd']['value'])

    def test_stale_audit_date_does_not_relocate_cycle(self):
        root = self.fixture()
        value = cycle('2026-11-23', 'risk_check', outcome='HOLD')
        value['audit'].update(session_date='2026-11-20', quote_ts_ms='1795208400000')
        self.save_cycle(root, value)
        data = self.data(root, '2026-11-20', '2026-11-23')
        self.assertFalse(data['dates'][0]['cycles'])
        self.assertEqual(1, len(data['dates'][1]['cycles']))
        self.assertTrue(any('Stale' in f for f in data['dates'][1]['cycles'][0]['flags']))
        self.assertEqual('NOT_APPLICABLE', data['dates'][1]['cycles'][0]['verification']['status'])

    def test_watch_unknown_metrics_not_zero_or_fake_run_ids(self):
        watch = self.data(self.fixture())['cloud_watch']
        self.assertTrue(all(v['value'] is None for v in watch['counts'].values()))
        self.assertIsNone(watch['credits']['value'])
        self.assertIsNone(watch['comparison_count']['value'])
        self.assertIsNone(watch['runs'])
        self.assertEqual('active', watch['schedules'][0]['status'])
        self.assertIsNone(watch['schedules'][0]['enabled'])
        self.assertNotIn('run_id', watch['schedules'][0])

    def test_any_date_cli_and_only_review_outputs(self):
        root = self.fixture()
        self.save_cycle(root, cycle('2030-01-02', 'risk_check', outcome='HOLD'))
        before = {p.relative_to(root): p.read_bytes() for p in root.rglob('*') if p.is_file()}
        result = subprocess.run([sys.executable, '-B', str(ROOT / 'tools/build_daily_review.py'), '--root', str(root), '--date', '2030-01-02'], capture_output=True, text=True)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual({'2030-01-02.md', 'cloud-watch.md', 'daily-review.json'}, {p.name for p in (root / 'reviews').iterdir()})
        for relative, content in before.items():
            self.assertEqual(content, (root / relative).read_bytes())
        self.assertEqual('2030-01-02', json.loads((root / 'reviews/daily-review.json').read_text())['dates'][0]['date'])

    def test_invalid_date_rejected(self):
        with self.assertRaises(ValueError):
            self.data(self.fixture(), '2026-11-31')

    def test_generation_uses_no_network_or_runtime_module(self):
        root = self.fixture()
        with patch('socket.socket', side_effect=AssertionError('network forbidden')), patch('subprocess.run', side_effect=AssertionError('runtime forbidden')):
            review.build(root, ['2026-11-20'])
        self.assertTrue((root / 'reviews/cloud-watch.md').is_file())

    def test_dedupe_order_id_not_cycle_id(self):
        root = self.fixture()
        first = cycle('2026-11-20', orders=[order()], cycle_id='reused')
        self.save_cycle(root, first, 'first.json')
        second = cycle('2026-11-20', 'evening_build', [order(order_id='other')], cycle_id='reused')
        self.save_cycle(root, second, 'second.json')
        self.assertEqual(2, self.data(root)['shortfall_summary']['submissions']['value'])

    def test_missing_matched_fifo_entry_not_guessed(self):
        root = self.fixture()
        sell = order('SELL')
        self.save_cycle(root, cycle('2026-11-20', orders=[sell]))
        self.history(root, [sell])
        self.bars(root, [('2026-11-20', 'QQQ', 100, 100)])
        result = self.data(root)['shortfall_summary']['roundtrip']
        self.assertEqual(10, result['unmatched_sell_qty']['value'])
        self.assertIsNone(result['weighted_bp']['value'])

    def test_behaviour_difference_rule_and_plan_gap_arithmetic(self):
        root = self.fixture()
        sell, buy = order('SELL', symbol='TQQQ', qty=706, price=40, order_id='sell'), order(qty=2, price=611, order_id='buy')
        value = cycle('2026-11-25', orders=[sell, buy], targets_usd={'QQQ': 39000, 'TQQQ': 0}, planned_changes_usd={'QQQ': 1652.75, 'TQQQ': -28000})
        value['audit']['positions'] = 'QQQ 61 sh 37347.25 usd; TQQQ 706 sh 28000 usd'
        self.save_cycle(root, value)
        data = self.data(root, '2026-11-25')
        note = next(n for n in data['dates'][0]['behaviour'] if n['kind'] == 'morning_buy_rule_conflict')
        self.assertEqual(1652.75, note['difference_usd']['value'])
        self.assertEqual(['sell'], note['sell_order_ids_before_buy'])
        self.assertTrue(note['exceeds_tolerance'])
        self.assertIn(':33', note['note'])
        value = cycle('2026-11-23', 'evening_build', [order('SELL', qty=3)], targets_usd={'QQQ': 39000}, planned_changes_usd={'TQQQ': 1})
        value['audit']['positions'] = 'QQQ 62 sh 40466.16 usd'
        self.save_cycle(root, value)
        note = next(n for n in self.data(root, '2026-11-23')['dates'][0]['behaviour'] if n['kind'] == 'outside_desktop_plan')
        self.assertEqual(1466.16, note['audit_excess_usd']['value'])

    def test_malformed_order_invalidates_notional_and_fifo_aggregates(self):
        root = self.fixture()
        line = order()
        self.save_cycle(root, cycle('2026-11-20', orders=[line, 'unparseable submission']))
        self.history(root, [line])
        self.bars(root, [('2026-11-20', 'QQQ', 100, 100)])
        data = self.data(root)
        self.assertIsNone(data['shortfall_summary']['per_fill']['weighted_bp']['value'])
        self.assertIsNone(data['shortfall_summary']['roundtrip']['unmatched_buy_qty']['value'])

    def test_nonfinite_raw_numbers_do_not_escape_into_json_metrics(self):
        root = self.fixture()
        value = cycle('2026-11-20', after=float('nan'), targets_usd={'QQQ': float('inf')})
        self.save_cycle(root, value)
        data = review.build(root, ['2026-11-20'])
        self.assertIsNone(data['dates'][0]['attribution']['endpoints']['morning_post'])
        json.dumps(data, allow_nan=False)

    def test_roundtrip_threshold_strictly_greater_than_five_bp(self):
        root = self.fixture()
        buy, sell = order(price='100.025'), order('SELL', price='99.975', order_id='sell')
        self.save_cycle(root, cycle('2026-11-20', orders=[buy]))
        self.save_cycle(root, cycle('2026-11-20', 'evening_build', [sell]))
        self.history(root, [buy, sell])
        self.bars(root, [('2026-11-20', 'QQQ', 100, 100)])
        result = self.data(root)['shortfall_summary']['roundtrip']
        self.assertEqual(5, result['weighted_bp']['value'])
        self.assertFalse(result['exceeds_5bp'])
        self.assertFalse(result['lots'][0]['exceeds_5bp'])

    def test_cross_symbol_fifo_never_matches(self):
        root = self.fixture()
        buy, sell = order(), order('SELL', symbol='TQQQ', order_id='sell')
        self.save_cycle(root, cycle('2026-11-20', orders=[buy, sell]))
        self.history(root, [buy, sell])
        self.bars(root, [('2026-11-20', 'QQQ', 100, 100), ('2026-11-20', 'TQQQ', 100, 100)])
        result = self.data(root)['shortfall_summary']['roundtrip']
        self.assertEqual([], result['lots'])
        self.assertEqual(10, result['unmatched_sell_qty']['value'])
        self.assertEqual(10, result['unmatched_buy_qty']['value'])

    def test_other_account_cycles_excluded_from_account_attribution(self):
        root = self.fixture()
        self.save_cycle(root, cycle('2026-11-20', account_id='other'))
        self.assertIsNone(self.data(root)['dates'][0]['attribution']['endpoints']['morning_post'])

    def test_historical_markdown_uses_asof_not_future_fifo_lots(self):
        root = self.fixture()
        buy, sell = order(), order('SELL', order_id='sell')
        self.save_cycle(root, cycle('2026-11-20', orders=[buy]))
        self.save_cycle(root, cycle('2026-11-23', orders=[sell]))
        self.history(root, [buy, sell])
        self.bars(root, [('2026-11-20', 'QQQ', 100, 100), ('2026-11-23', 'QQQ', 100, 100)])
        review.build(root, ['2026-11-20', '2026-11-23'])
        self.assertNotIn('| buy → sell | QQQ', (root / 'reviews/2026-11-20.md').read_text())
        self.assertIn('| buy → sell | QQQ', (root / 'reviews/2026-11-23.md').read_text())

    def test_cancel_replace_uses_exact_history_microsecond_timestamps(self):
        root = self.fixture()
        cancel, replacement = order(qty=707, price=0, status='CANCELED', filled=0, order_id='cancel'), order(qty=706, order_id='replacement')
        self.save_cycle(root, cycle('2026-11-24', 'evening_build', [cancel, replacement]))
        self.history(root, [cancel, replacement])
        snapshot = json.loads((root / review.MARKET_SOURCE).read_text())
        rows = snapshot['readbacks'][-1]['response']['data']['orders']
        rows[0].update(create_time='1795552879000000', update_time='1795552946000000')
        rows[1].update(create_time='1795552968000000', update_time='1795552983000000')
        write_json(root, review.MARKET_SOURCE, snapshot)
        note = next(n for n in self.data(root, '2026-11-24')['dates'][0]['behaviour'] if n['kind'] == 'cancel_replace')
        self.assertEqual('2026-11-24T15:42:26.000000-05:00', note['canceled_update_et'])
        self.assertEqual('2026-11-24T15:42:48.000000-05:00', note['replacement_created_et'])
        self.assertEqual((Decimal(rows[1]['create_time']) - Decimal(rows[0]['update_time'])) / Decimal(1000000), note['seconds_cancel_to_replacement']['value'])
        self.assertIn('does not prove', note['note'])

    def test_full_saved_archive_in_isolated_root_reconciles_and_arithmetic(self):
        root = self.fixture()
        for directory, pattern in (('logs/cycles', '*.json'), ('evidence', 'task021-*.json')):
            for source in (ROOT / directory).glob(pattern):
                (root / directory / source.name).write_bytes(source.read_bytes())
        (root / 'logs/decision_log.jsonl').write_bytes((ROOT / 'logs/decision_log.jsonl').read_bytes())
        # Normalize real absolute ledger identities into this isolated copy.
        ledger = root / 'logs/decision_log.jsonl'
        ledger.write_text(ledger.read_text().replace(str(ROOT), str(root)))
        data = review.build(root)
        self.assertEqual(list(review.DEFAULT_DATES), [d['date'] for d in data['dates']])
        orders = [o for d in data['dates'] for o in d['orders']]
        self.assertTrue(all(o['history_reconciliation']['status'] == 'MATCH' for o in orders))
        for o in orders:
            qty = review.number(o['filled_qty']['value'])
            if qty:
                price = review.number(o['fill_price']['value'])
                benchmark = review.number(o['benchmark']['price']['value'])
                expected = (price - benchmark) * qty * (1 if o['side'] == 'BUY' else -1)
                self.assertAlmostEqual(float(expected), o['shortfall_usd']['value'])
                self.assertAlmostEqual(float(expected / (benchmark * qty) * review.BP), o['shortfall_bp']['value'])
        self.assertIsNone(data['dates'][0]['attribution']['overnight_usd']['value'])
        self.assertEqual('PARTIAL', data['dates'][-1]['coverage']['status'])
        self.assertIsNone(data['dates'][-1]['attribution']['intraday_usd']['value'])
        self.assertTrue(all(d['fees']['total_estimate_usd']['value'] is not None for d in data['dates']))
        self.assertTrue(data['shortfall_summary']['roundtrip']['exceeds_5bp'])
        self.assertTrue(all(m['value'] is None for m in data['cloud_watch']['counts'].values()))


if __name__ == '__main__':
    unittest.main()
