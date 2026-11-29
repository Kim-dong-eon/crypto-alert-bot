from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from src.ict_engine import Bar
from src.ict_watch_alerts import (FIVE, FOUR, HOUR, WatchBlock, cisd_at, deliver_watch_alerts,
                                  format_watch_alert, four_hour_blocks, scan_watch_alerts)
from src.overlap_delivery import OverlapLedger


def fixture():
    bars = [Bar(i * FIVE, 106, 107, 105, 106, 100) for i in range(25)]
    bars[21] = Bar(21 * FIVE, 106, 106, 102, 103, 100)
    bars[22] = Bar(22 * FIVE, 103, 110, 102, 109, 170)
    bars[23] = Bar(23 * FIVE, 109, 110, 106, 108, 100)
    bars[24] = Bar(24 * FIVE, 108, 110, 106, 109, 100)
    frames = {'5m': bars, '1h': [Bar(0, 106, 107, 105, 106), Bar(HOUR, 106, 110, 102, 108)],
              '4h': [Bar(-FOUR, 106, 107, 105, 106)]}
    blocks = [WatchBlock('1h', 1, 102, 103, 101, 0),
              WatchBlock('4h', -1, 109, 111, 115, 23 * FIVE, 'CHoCH', 23 * FIVE)]
    return frames, blocks


class WatchSignals(TestCase):
    def test_both_reasons_share_one_message_and_only_first_touch(self):
        frames, blocks = fixture()
        with patch('src.ict_watch_alerts.available_blocks', return_value=blocks):
            events = scan_watch_alerts('BTCUSDT', frames, 25 * FIVE)
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(event['closed'], 24 * FIVE)
        self.assertEqual([(item['kind'], item['direction']) for item in event['reasons']], [('cisd', 1), ('ob', -1)])
        self.assertAlmostEqual(event['reasons'][0]['price'], 106.69)
        self.assertIn('거래량 1.70배', format_watch_alert(event))
        self.assertIn('CHoCH · FVG 동반', format_watch_alert(event))

    def test_cisd_volume_is_strict_and_direction_is_symmetric(self):
        frames, _ = fixture()
        bars = frames['5m']
        bars[22] = replace(bars[22], volume=150)
        self.assertIsNone(cisd_at(bars, 22, 1))
        bars[22] = replace(bars[22], volume=151)
        self.assertIsNotNone(cisd_at(bars, 22, 1))
        mirrored = [Bar(b.timestamp, 200-b.open, 200-b.low, 200-b.high, 200-b.close, b.volume) for b in bars]
        other = cisd_at(mirrored, 22, -1)
        self.assertAlmostEqual(other[0], 93.31)
        self.assertEqual(other[1:], (98, 1.51))

    def test_same_bar_origin_breach_cancels_pullback(self):
        frames, blocks = fixture()
        frames['5m'][23] = replace(frames['5m'][23], low=101.5)
        with patch('src.ict_watch_alerts.available_blocks', return_value=blocks):
            events = scan_watch_alerts('BTCUSDT', frames, 25 * FIVE)
        self.assertEqual([reason['kind'] for reason in events[0]['reasons']], ['ob'])

    def test_requires_five_minute_close_and_contiguous_history(self):
        frames, blocks = fixture()
        with patch('src.ict_watch_alerts.available_blocks', return_value=blocks):
            self.assertEqual(scan_watch_alerts('BTCUSDT', frames, 25 * FIVE - 1), [])
            frames['5m'].pop(10)
            self.assertEqual(scan_watch_alerts('BTCUSDT', frames, 25 * FIVE), [])

    def test_displacement_ob_created_only_after_break_close(self):
        bars = [Bar(i * FOUR, 99, 102, 98, 100) for i in range(20)]
        bars.extend([Bar(20 * FOUR, 100, 106, 99, 104),
                     Bar(21 * FOUR, 104, 105, 97, 101),
                     Bar(22 * FOUR, 101, 112, 100, 111),
                     Bar(23 * FOUR, 112, 119, 109, 118)])
        self.assertEqual(four_hour_blocks(bars[:22]), [])
        block, = four_hour_blocks(bars)
        self.assertEqual((block.created, block.low, block.high, block.boundary), (23 * FOUR, 101, 104, 97))
        self.assertEqual(block.fvg_at, 24 * FOUR)

    def test_old_contact_in_upper_only_history_is_not_replayed(self):
        from src.ict_watch_alerts import available_blocks

        block = WatchBlock('4h', 1, 90, 96, 88, FOUR)
        prior = [Bar(FOUR, 99, 100, 95, 99), Bar(2 * FOUR, 100, 102, 99, 101)]
        with patch('src.ict_watch_alerts.four_hour_blocks', return_value=[block]):
            self.assertEqual(available_blocks({'1h': [], '4h': prior}, 2 * FOUR), [])


class TelegramStub:
    def __init__(self, outcome):
        self.last_receipt = {'outcome': outcome}
        self.texts = []

    def send(self, text):
        self.texts.append(text)
        return self.last_receipt['outcome'] == 'confirmed'


class WatchDelivery(TestCase):
    def test_receipt_survives_restart_and_only_explicit_reject_retries(self):
        frames, blocks = fixture()
        with patch('src.ict_watch_alerts.available_blocks', return_value=blocks):
            events = scan_watch_alerts('BTCUSDT', frames, 25 * FIVE)
        with TemporaryDirectory() as path:
            ledger_path = Path(path) / 'state.json'
            ledger = OverlapLedger(ledger_path)
            sender = TelegramStub('rejected')
            self.assertEqual(deliver_watch_alerts(events, ledger, sender.send, 25 * FIVE)['failed'], 1)
            sender.last_receipt['outcome'] = 'unknown'
            self.assertEqual(deliver_watch_alerts(events, ledger, sender.send, 25 * FIVE)['uncertain'], 1)
            sender.last_receipt['outcome'] = 'confirmed'
            ledger = OverlapLedger(ledger_path)
            self.assertEqual(deliver_watch_alerts(events, ledger, sender.send, 25 * FIVE)['sent'], 0)
            new_event = dict(events[0], id='ETHUSDT:other', symbol='ETHUSDT')
            self.assertEqual(deliver_watch_alerts([new_event], ledger, sender.send, 25 * FIVE)['sent'], 1)
            self.assertEqual(len(sender.texts), 3)
            self.assertEqual(ledger.state['delivered'], {})
