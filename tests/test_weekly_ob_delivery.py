from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from src.ict_engine import Bar, TF_MS
from src.ob_cisd_alerts import pullback, scan_perp
from src.watchlist_photo import watch_caption
from src.weekly_ob_delivery import RECEIPTS, deliver_ob_photos, first_touch, ob_status, weekly_events


class WeeklyOBTests(TestCase):
    def test_four_hour_photo_waits_for_closed_five_minute_confirmation(self):
        four, five = TF_MS['4h'], TF_MS['5m']
        instrument = {'baseCoin':'BTC', 'symbol':'BTCUSDT', 'priceMultiplier':'0.1'}
        zone = {'lo':100, 'hi':101, 'side':1, 'boundary':99.6, 'formed':four,
                'formation':{'pivot':103, 'breakoutVolume':1.25}}
        upper = [Bar(0, 100, 104, 99.6, 103, 10), Bar(four, 103, 107, 102, 105, 10)]
        lower = [Bar(four+i*five, 104, 105, 103, 104, 10) for i in range(48)]
        lower.extend((Bar(2*four, 104, 105, 100.1, 100.5, 10),
                      Bar(2*four+five, 100.5, 104.5, 100.3, 104.4, 10),
                      Bar(2*four+2*five, 104.4, 105, 104.1, 104.8, 10)))
        frames = {'4h':upper, '5m':lower}
        close = 2*four + 3*five
        self.assertEqual(ob_status(instrument, frames, close, '4h'), 'checked')
        self.assertEqual(ob_status(instrument, {'4h':upper, '5m':lower[:-1]}, close, '4h'), 'data_unavailable')
        self.assertEqual(ob_status({**instrument,'baseCoin':'AMZN'}, frames, close, '4h'), 'outside_scope')
        with patch('src.ob_cisd_alerts.upper_zones', return_value=[zone]):
            self.assertEqual(scan_perp(instrument, frames, close-1), [])
            [event] = scan_perp(instrument, frames, close)
        self.assertEqual(event['stamp'], close)
        self.assertEqual(event['zone']['plan'], {'entry':104.8, 'stop':99.5, 'target':120.7})
        self.assertIn('[4시간봉→5분봉]', watch_caption(event))
        self.assertIn('참고가 기준 3R 120.7', watch_caption(event))
        self.assertIn('4시간봉 돌파 거래량 1.25배 · 기준 1.20배', watch_caption(event))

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
            dry_run = deliver_ob_photos([event], ledger, None, 60_000, Path(tmp), preview=True)
            self.assertEqual(dry_run['previewed'], 1)
            self.assertEqual(ledger.state, {})
            self.assertEqual(deliver_ob_photos([event], ledger, send, 60_000, tmp)['sent'], 1)
            self.assertEqual(deliver_ob_photos([event], ledger, send, 120_000, tmp)['sent'], 0)
        self.assertEqual(ledger.state[RECEIPTS][event['id']]['outcome'], 'confirmed')
        send.assert_called_once()
        self.assertEqual(len(send.call_args.args[0]), 1)
        self.assertEqual(send.call_args.args[0][0][1], '근거 두 줄')

    def test_four_hour_and_weekly_photos_use_separate_delivery_records(self):
        ledger = SimpleNamespace(state={}, save=Mock())
        send = Mock(return_value=True)
        weekly = {'id':'weekly:BTC:1', 'symbol':'BTCUSDT.P', 'stamp':60_000}
        shorter = {**weekly, 'id':'four-hour:BTC:1'}
        with TemporaryDirectory() as tmp, patch('src.watchlist_photo.render_watch_photo',
                                                 side_effect=lambda event, path, **kwargs: path), \
                patch('src.watchlist_photo.watch_caption', return_value='entry'):
            self.assertEqual(deliver_ob_photos([weekly], ledger, send, 60_000, tmp)['sent'], 1)
            self.assertEqual(deliver_ob_photos([shorter], ledger, send, 60_000, tmp, tf='4h')['sent'], 1)
            self.assertEqual(deliver_ob_photos([shorter], ledger, send, 120_000, tmp, tf='4h')['sent'], 0)
        self.assertEqual(set(ledger.state[RECEIPTS]), {weekly['id']})
        self.assertEqual(set(ledger.state['four_hour_ob_cisd_receipts']), {shorter['id']})
        self.assertNotEqual(send.call_args_list[0].args[0][0][0], send.call_args_list[1].args[0][0][0])

    def test_uncertain_upload_is_not_sent_twice(self):
        ledger = SimpleNamespace(state={}, save=Mock())
        send = Mock(side_effect=TimeoutError)
        event = {'id':'weekly:BTC:2', 'symbol':'BTCUSDT.P', 'stamp':60_000}
        with TemporaryDirectory() as tmp, patch('src.watchlist_photo.render_watch_photo',
                                                 side_effect=lambda event, path, **kwargs: path), \
                patch('src.watchlist_photo.watch_caption', return_value='근거 두 줄'):
            self.assertEqual(deliver_ob_photos([event], ledger, send, 60_000, tmp)['uncertain'], 1)
            self.assertEqual(deliver_ob_photos([event], ledger, send, 120_000, tmp)['sent'], 0)
        self.assertEqual(ledger.state[RECEIPTS][event['id']]['outcome'], 'unknown')
        send.assert_called_once()
