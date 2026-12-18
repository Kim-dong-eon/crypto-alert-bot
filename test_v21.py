import unittest
import tempfile
import json
from pathlib import Path
from unittest.mock import patch
import numpy as np
import run_v21 as bot


class Rules(unittest.TestCase):
    t = 1797258900

    def test_hours(self):
        from datetime import datetime,timezone
        t=int(datetime(2026,12,14,14,30,tzinfo=timezone.utc).timestamp())
        for sym in ('XAU','XPT','ZEC','BTC', *bot.US_EQUITIES):
            self.assertFalse(bot.eligible({},sym,t))
            self.assertEqual(bot.session(sym,t+300),('미국',5))
            self.assertIsNone(bot.session(sym,t+395*60))
        self.assertIsNone(bot.session('ZHIPU',t-10*3600))
        self.assertEqual(bot.session('KUAISHOU',t-9*3600),('홍콩',180))
        self.assertEqual(bot.session('MEDIATEK',t-13*3600),('대만',30))
        self.assertEqual(bot.session('ASML',t-6*3600),('암스테르담',30))
        good_friday = int(datetime(2027, 3, 26, 14, tzinfo=timezone.utc).timestamp())
        self.assertIsNone(bot.session('NVDA', good_friday))

    def test_caption(self):
        bars=np.zeros((48,6))
        bars[:,0]=self.t-900*np.arange(48,0,-1)
        ctx=dict(bars=bars,small=900,first=44)
        for model in bot.LABEL:
            feed,stamp,candle,rule=bot.guide('QQQ',model,ctx)
            self.assertIn('QQQ',feed)
            self.assertEqual(rule.startswith('필수'),model in ('Break','Flex'))
            self.assertEqual(candle.startswith('①'),model in ('Flex','Bounce'))
            self.assertIn(bot.datetime.fromtimestamp(bars[44 if model in ('Flex','Bounce') else 47,0],bot.KST).strftime('%H:%M'),stamp)

    def test_volume_footer_covers_watchlist(self):
        from v21_volume import futures_chart, spot_reference, volume_footer
        self.assertEqual(len(bot.MARKETS), 16)
        for symbol in bot.MARKETS:
            footer = volume_footer(symbol, 15)
            self.assertEqual(footer.count("https://www.tradingview.com/chart/"), 2)
            self.assertEqual(footer.count("interval=15"), 2)
            self.assertIn(futures_chart(symbol), footer)
            self.assertIn(spot_reference(symbol)[1], footer)
        self.assertEqual(futures_chart("MEDIATEK"), "BITGET:MEDIATEKUSDT.P")
        self.assertEqual(spot_reference("ZEC"), ("현물 거래대금 1위", "BINANCE:ZECUSDT"))
        self.assertEqual(spot_reference("NVDA"), ("현물 거래량 · 원시장", "NASDAQ:NVDA"))
        self.assertIn("장외 거래량 집계 없음", volume_footer("XPT", 5))

    def test_us_equity_windows(self):
        from datetime import datetime, timezone
        opening = int(datetime(2026, 12, 14, 14, 30, tzinfo=timezone.utc).timestamp())
        early_opening = int(datetime(2026, 11, 27, 14, 30, tzinfo=timezone.utc).timestamp())
        y = np.array([[0, 100, 101, 99, 100, 0, 0]], dtype=float)
        events = [(-3600, 'Break', 1, 100, 98), (-3600, 'FVG', 1, 100, 98)]
        bar = np.array([[0, 99, 101, 99, 101, 0]], dtype=float)
        with patch.object(bot, 'generate', return_value=events) as generate, patch.object(bot, 'rebounds') as bounce:
            for start, minutes, expected in ((opening, 180, 'Break'), (opening, 185, 'FVG'),
                                             (opening, 385, 'FVG'), (opening, 390, None),
                                             (early_opening, 205, 'FVG'), (early_opening, 210, None)):
                t = start + minutes * 60
                y[-1, 0] = t
                generate.reset_mock()
                generate.return_value = events[:1] if expected == 'Break' else events
                charts = {(t, f, model, side): {"bars": bar} for f, model, side, _, _ in events}
                result = bot.select("NVDA", t, y, charts)
                self.assertEqual(result[2] if result else None, expected)
                self.assertEqual(generate.called, expected is not None)
            bounce.assert_not_called()

    def test_routing(self):
        t=self.t
        y=np.tile([0,100,101,99,100,0,0],(50,1)).astype(float)
        y[:,0]=t-300*np.arange(49,-1,-1)
        y[-2,4]=101
        c={(t,-3600,'Break',1):dict(bars=y[:-1,:6])}
        with patch.object(bot,'generate',return_value=[(-3600,'Break',1,100,98)]) as gen,patch.object(bot,'rebounds',return_value=[]) as bounce:
            for minute in (120,125,180,185):
                gen.reset_mock();bounce.reset_mock()
                with patch.object(bot,'session',return_value=('미국',minute)):
                    h=bot.select('BTC',t,y,c)
                    self.assertEqual(gen.called,minute<=180)
                    self.assertEqual(bounce.called,minute>120)
                    if minute<=180:self.assertEqual(h[3:7],(100,98,108,4))
            y[-2,4]=100.9
            self.assertIsNone(bot.select('BTC',t,y,c))

    def test_photo(self):
        with patch.dict(bot.os.environ,TELEGRAM_BOT_TOKEN="dummy",TELEGRAM_CHAT_ID="test"),patch.object(bot.requests,'post') as post:
            bot.telegram(('caption',b'photo'))
            self.assertTrue(post.call_args.args[0].endswith('/sendPhoto'))
            self.assertEqual(post.call_args.kwargs['data']['caption'],'caption')
            self.assertEqual(post.call_args.kwargs['files']['photo'][1],b'photo')

    @patch("builtins.print")
    def test_receipts(self, _output):
        with tempfile.TemporaryDirectory() as folder, patch.object(bot.time,"time",return_value=self.t+20), patch.object(bot,"telegram") as send:
            path = Path(folder)/"receipt.json"
            args = ({},path,"BTC",self.t,("preview",b"image"))
            with patch.object(Path,"write_bytes"), patch.object(Path,"mkdir"):
                bot.deliver(*args,False)
            send.assert_not_called()
            send.return_value=False
            with self.assertRaises(RuntimeError):
                bot.deliver(*args,True)
            self.assertFalse(path.exists())
            send.return_value=True
            bot.deliver(*args,True)
            state=json.loads(path.read_text())
            bot.deliver(state,*args[1:],True)
            self.assertEqual(send.call_count,2)

    def test_stale(self):
        with patch.object(bot,"get",return_value={"data":[[1000,1,2,1,2,5,6,7]]}):
            with self.assertRaises(bot.FeedError):
                bot.candles("BTC",self.t,count=24)


if __name__=="__main__":
    unittest.main()
