from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from src.ict_engine import Bar, TF_MS
from src.ob_cisd_alerts import pullback
from src.weekly_ob_delivery import RECEIPTS, deliver_weekly, first_touch, weekly_events


class WeeklyOBTests(TestCase):
    def test_pullback_needs_its_own_close_and_calculates_structural_risk(self):
        four = TF_MS['4h']
        history = [(Bar(i*four, *values, 10), (i+1)*four)
                   for i, values in enumerate(((104, 105, 100.1, 100.5), (100.5, 104.5, 100.3, 104.4),
                                               (104.4, 105, 104.1, 104.8)))]
        zone = {'lo': 100, 'hi': 101, 'side': 1, 'boundary': 99.6}
        pending = pullback(history[:2], 0, zone, '4h', TF_MS['1w'], 2*four, '0.1')
        self.assertIsNone(pending)
        ready = pullback(history, 0, zone, '4h', TF_MS['1w'], 3*four, '0.1')
        self.assertEqual((ready['signal'], ready['confirmed']), (2*four, 3*four))
        self.assertEqual(ready['cisdLevel'], 104)
        self.assertEqual(ready['plan'], {'entry':104.8, 'stop':99.5, 'target':120.7})
        broken = [*history[:2], (Bar(2*four, 104.4, 105, 103.9, 104.8, 10), 3*four)]
        self.assertIsNone(pullback(broken, 0, zone, '4h', TF_MS['1w'], 3*four, '0.1'))

    def test_touch_uses_known_five_minute_close(self):
        five = TF_MS['5m']
        candles = [Bar(i*five, 103, 104, 100.5 if i == 9 else 102, 103, 1) for i in range(48)]
        market = Mock()
        zone = {'lo':100, 'hi':101}
        self.assertEqual(first_touch(market, 'BTCUSDT', candles, 0, zone), 10*five)
        market.get.assert_not_called()
        market.get.return_value = {'data': [[b.timestamp,b.open,b.high,b.low,b.close,b.volume] for b in candles[::-1]]}
        self.assertEqual(first_touch(market, 'BTCUSDT', (), 0, zone), 10*five)
        market.get.return_value['data'].pop()
        with self.assertRaisesRegex(ValueError, 'Incomplete'):
            first_touch(market, 'BTCUSDT', (), 0, zone)

    def test_incomplete_week_or_old_four_hour_close_does_not_trigger(self):
        # Monday midnight UTC, so the active week and 4H bar start together.
        monday = 4*TF_MS['1d']
        close = monday + TF_MS['4h']
        frames = {'1w':[Bar(monday, 100, 101, 99, 100, 1)],  # currently open
                  '4h':[Bar(monday, 100, 101, 99, 100, 1)]}
        market = Mock()
        with patch('src.weekly_ob_delivery.scan_perp') as scan:
            self.assertEqual(weekly_events(market, {'baseCoin':'BTC','symbol':'BTCUSDT'}, frames, close), [])
            self.assertEqual(weekly_events(market, {'baseCoin':'BTC','symbol':'BTCUSDT'}, frames, close+15*60_000), [])
            scan.assert_not_called()

    def test_one_photo_with_caption_and_no_duplicate(self):
        ledger = SimpleNamespace(state={}, save=Mock())
        send = Mock(return_value=True)
        event = {'id':'weekly:BTC:1', 'symbol':'BTCUSDT.P', 'stamp':60_000}
        with TemporaryDirectory() as tmp, patch('src.watchlist_photo.render_watch_photo',
                                                 side_effect=lambda event, path, **kwargs: path), \
                patch('src.watchlist_photo.watch_caption', return_value='근거 두 줄'):
            dry_run = deliver_weekly([event], ledger, None, 60_000, Path(tmp), preview=True)
            self.assertEqual(dry_run['previewed'], 1)
            self.assertEqual(ledger.state, {})
            self.assertEqual(deliver_weekly([event], ledger, send, 60_000, tmp)['sent'], 1)
            self.assertEqual(deliver_weekly([event], ledger, send, 120_000, tmp)['sent'], 0)
        self.assertEqual(ledger.state[RECEIPTS][event['id']]['outcome'], 'confirmed')
        send.assert_called_once()
        self.assertEqual(len(send.call_args.args[0]), 1)
        self.assertEqual(send.call_args.args[0][0][1], '근거 두 줄')

    def test_uncertain_upload_is_not_sent_twice(self):
        ledger = SimpleNamespace(state={}, save=Mock())
        send = Mock(side_effect=TimeoutError)
        event = {'id':'weekly:BTC:2', 'symbol':'BTCUSDT.P', 'stamp':60_000}
        with TemporaryDirectory() as tmp, patch('src.watchlist_photo.render_watch_photo',
                                                 side_effect=lambda event, path, **kwargs: path), \
                patch('src.watchlist_photo.watch_caption', return_value='근거 두 줄'):
            self.assertEqual(deliver_weekly([event], ledger, send, 60_000, tmp)['uncertain'], 1)
            self.assertEqual(deliver_weekly([event], ledger, send, 120_000, tmp)['sent'], 0)
        self.assertEqual(ledger.state[RECEIPTS][event['id']]['outcome'], 'unknown')
        send.assert_called_once()
