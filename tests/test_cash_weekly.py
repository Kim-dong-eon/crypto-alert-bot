from datetime import date, time
from unittest import TestCase
from unittest.mock import patch

from src.cash_weekly import (ASIAN, CASH_BASES, HALF_HOUR, HONG_KONG, NEW_YORK,
                             SHANGHAI, at, expected_close, intraday, scan_cash_markets, slots)
from src.ict_engine import Bar, TF_MS
from src.ob_cisd_alerts import pullback


MONDAY = date(2026, 11, 30)


def source(intervals, venue, market_time, session_end):
    times = [a//1000 for a, _ in intervals]
    size = len(times)
    return {'timestamp': times,
            'meta': {'regularMarketTime': market_time//1000,
                     'tradingPeriods': [[{'start':at(MONDAY, venue.regular[0][0], venue)//1000,
                                          'end':session_end//1000}]]},
            'indicators': {'quote': [{'open':[101]*size, 'high':[102]*size, 'low':[99]*size,
                                      'close':[100]*size, 'volume':[1]*size}]}}


class CashWeeklyTests(TestCase):
    def test_registered_cash_uses_native_codes_and_weekend_has_no_requests(self):
        self.assertEqual(len(CASH_BASES), 21)
        self.assertEqual(ASIAN, {'POPMART':'9992.HK', 'MEITUAN':'3690.HK', 'UNITREE':'688836.SS'})
        sunday = at(date(2026, 11, 29), time(14, 31), HONG_KONG)
        with patch('src.cash_weekly.reply') as fetch:
            rows = scan_cash_markets(('BTC', 'POPMART', 'MRK'), '.', sunday)
            fetch.assert_not_called()
        self.assertEqual(set(rows), {'POPMART', 'MRK'})
        self.assertEqual(rows['POPMART']['status'], 'waiting_session')
        self.assertEqual(rows['POPMART']['symbol'], '9992.HK')

    def test_four_traded_hours_respect_lunch_and_no_open_candle(self):
        for venue, expected in ((NEW_YORK,time(13,30)), (HONG_KONG,time(14,30)), (SHANGHAI,time(15))):
            with self.subTest(currency=venue.currency):
                intervals = list(slots(MONDAY, venue))
                target = at(MONDAY, expected, venue)
                self.assertEqual(expected_close(venue, target), target)
                self.assertIsNone(expected_close(venue, target-60_000))
                still_forming = source(intervals[:8], venue, target-60_000, intervals[-1][1])
                _, completed, _, _ = intraday(still_forming, venue, target)
                self.assertFalse(completed)
                finished = source(intervals[:9], venue, target, intervals[-1][1])
                bars, completed, _, _ = intraday(finished, venue, target)
                self.assertEqual([close for bar, close in bars if bar.timestamp in completed], [target])

    def test_half_day_does_not_turn_three_and_a_half_hours_into_a_trigger(self):
        close = at(MONDAY, time(13), NEW_YORK)
        regular = list(slots(MONDAY, NEW_YORK))
        payload = source(regular[:7], NEW_YORK, close, close)
        bars, completed, _, _ = intraday(payload, NEW_YORK, close+HALF_HOUR)
        self.assertEqual(len(bars), 1)
        self.assertEqual(bars[0][1], close)
        self.assertFalse(completed)

    def test_pullback_can_use_a_full_stock_bar_with_a_lunch_gap(self):
        four = TF_MS['4h']
        gap = TF_MS['1h']
        start = [0, 24*gap, 48*gap]
        history = [(Bar(opening, *values, 10), opening+four+gap)
                   for opening, values in zip(start, ((104,105,100.1,100.5), (100.5,104.5,100.3,104.4),
                                                      (104.4,105,104.1,104.8)))]
        zone = {'lo':100, 'hi':101, 'side':1, 'boundary':99.6}
        now = history[-1][1]
        waiting = pullback(history, 0, zone, '4h', TF_MS['1w'], now, None, full_starts=set(start[:2]))
        self.assertIsNone(waiting)
        ready = pullback(history, 0, zone, '4h', TF_MS['1w'], now, None, full_starts=set(start))
        self.assertEqual(ready['plan'], {'entry':104.8, 'stop':99.6, 'target':120.4})
