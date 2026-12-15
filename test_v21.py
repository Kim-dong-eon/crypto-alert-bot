import unittest
import tempfile
import json
from pathlib import Path
from unittest.mock import patch
import numpy as np
import run_v21 as bot


class Rules(unittest.TestCase):
    t = 1797208800

    def test_filters(self):
        self.assertTrue(bot.filters("Break",.5,2,1))
        self.assertFalse(bot.filters("Break",.499,2,1))
        self.assertFalse(bot.filters("Break",.9,1,1))
        self.assertTrue(bot.filters("FVG",.1,2,1))
        self.assertFalse(bot.filters("FVG",.9,1,2))
        self.assertTrue(bot.filters("Bounce",.1,1,2))

    def test_lock(self):
        self.assertFalse(bot.eligible({"BTC":self.t-3600},"BTC",self.t))
        self.assertTrue(bot.eligible({"BTC":self.t-3900},"BTC",self.t))

    def test_signal(self):
        y = np.array([[self.t-i*300,100,101,99,101,1,2 if i<=12 else 1]
                      for i in range(24,-1,-1)],float)
        live = np.ones(25,bool)
        event = (self.t,-3600,"Break",1,100,98,1.2,0,4)
        with patch.object(bot,"oneasset",return_value=[event]) as fn:
            def test():
                return bot.select("BTC",self.t,y[:,:6],y,live)
            hit = test()
            self.assertEqual(hit[3:7],(100,98,108,4))
            self.assertIn("BTCUSDT",bot.message("BTC",self.t,hit))
            fn.return_value = [event,(self.t,-14400,"FVG",-1,100,102,1,0,4)]
            self.assertIsNone(test())
            fn.return_value = [event]
            y[-1,2]=108
            self.assertIsNone(test())
            live[-2]=False
            with self.assertRaises(bot.FeedError):
                test()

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

    def test_bitget_only(self):
        rows=[[1000*(self.t-i*300),1,2,1,2,5,6,7] for i in range(25)]
        with patch.object(bot,"get",return_value={"data":rows}) as get:
            for sym in bot.MARKETS:
                bars=bot.candles(sym,self.t,count=24)
                self.assertEqual(bars[-1,6],6)
                self.assertEqual(get.call_args.kwargs["symbol"],sym+"USDT")
                self.assertEqual(get.call_args.args[0],"https://api.bitget.com/api/v3/market/candles")

    def test_photo_caption(self):
        from v21_chart import render
        a=np.array([[self.t-i*300,100,102,98,101,5] for i in range(48,0,-1)])
        ctx=dict(bars=a,upper=a[-25:],small=300,first=46,begin=0,
                 support=99,resistance=101,bottom=98,top=102)
        with patch.dict(bot.os.environ,TELEGRAM_BOT_TOKEN="test",TELEGRAM_CHAT_ID="test"), patch.object(bot.requests,"post") as post:
            post.return_value.status_code=200
            post.return_value.json.return_value={"ok":True}
            for model in ["Break","Bounce","FVG"]:
                hit=(1,-3600,model,101,99,109,4,1.3,.7,2,1,1.5)
                text=bot.message("ZEC",self.t,hit)
                photo=render("ZEC",self.t,hit,ctx,"Bitget")
                self.assertTrue(photo.startswith(b"\x89PNG"))
                self.assertTrue(bot.telegram((text,photo)))
                self.assertTrue(post.call_args.args[0].endswith("/sendPhoto"))
                self.assertEqual(post.call_args.kwargs["data"]["caption"],text)
                self.assertEqual(post.call_args.kwargs["files"]["photo"][1],photo)

    def test_native_sources(self):
        for sym,feed in bot.MARKETS.items():
            if not feed:
                continue
            q=dict(high=[13]*25,low=[9]*25,close=[11]*25,volume=[1]*12+[2]*12+[9999])
            end=bot.datetime(2026,12,14,3,tzinfo=bot.timezone.utc).timestamp()
            data=dict(meta=dict(currency=bot.currency(feed),symbol=feed,regularMarketTime=end),
                      timestamp=[end-i*300 for i in range(24,-1,-1)],indicators=dict(quote=[q]))
            ref=bot.native_bars(data,feed,end)
            self.assertNotIn(end,ref)
            mult={"GC=F":100,"NQ=F":20,"PL=F":50}.get(feed,1)
            self.assertEqual(bot.native_totals(ref,feed,end),(264*mult,132*mult))
            del ref[end-900]
            self.assertTrue(np.isnan(bot.native_totals(ref,feed,end)).all())

    def test_native_gate(self):
        y=np.array([[self.t-i*300,100,101,99,101,1,2 if i<=12 else 1]
                    for i in range(24,-1,-1)],float)
        event=(self.t,-3600,"Break",1,100,98,1.2,0,4)
        with patch.object(bot,"oneasset",return_value=[event]) as fn:
            def run(totals):
                return bot.select("XAU",self.t,y[:,:6],y,np.ones(25,bool),totals=totals)
            self.assertIsNone(run((1,2)))
            self.assertIsNone(run(None))
            hit=run((2,1))
            self.assertIn("GC=F",bot.message("XAU",self.t,hit))
            self.assertIn(" USD\n",bot.message("XAU",self.t,hit))
            fn.return_value=[(self.t,-14400,"Bounce",1,100,98,.9,1.3,2)]
            self.assertIsNotNone(run(None))

    def test_hk_lunch(self):
        t=int(bot.datetime(2026,12,14,6,tzinfo=bot.timezone.utc).timestamp())
        ref={t-i*300:(1,1) for i in list(range(1,13))+list(range(25,37))}
        self.assertEqual(bot.native_totals(ref,"0100.HK",t),(12,12))

    def test_new_sessions(self):
        def t(h,m=0,month=12,day=14):
            return int(bot.datetime(2026,month,day,h,m,tzinfo=bot.timezone.utc).timestamp())
        self.assertEqual(bot.MARKETS["KUAISHOU"],"1024.HK")
        self.assertEqual(bot.currency(bot.MARKETS["MEDIATEK"]),"TWD")
        self.assertEqual(bot.MARKETS["LLY"],"LLY")
        for sym,yes,no in [
            ("KUAISHOU",[t(1,35),t(4),t(5,5),t(8)],[t(1,30),t(4,5),t(5),t(8,5)]),
            ("MEDIATEK",[t(1,5),t(5,30)],[t(1),t(5,35)]),
            ("LLY",[t(14,35),t(21),t(13,35,7,6)],[t(14,30),t(21,5),t(20,5,7,6),t(15,0,12,25)])]:
            for k in yes:self.assertTrue(bot.eligible({},sym,k))
            for k in no:self.assertFalse(bot.eligible({},sym,k))
        end=t(1,5)
        ref={t(5,30,12,11)-i*300:(1,1) for i in range(1,24)}
        ref[t(1)]=(2,2)
        self.assertEqual(bot.native_totals(ref,"2454.TW",end),(13,12))

    def test_stale(self):
        with patch.object(bot,"get",return_value={"data":[[1000,1,2,1,2,5,6,7]]}):
            with self.assertRaises(bot.FeedError):
                bot.candles("BTC",self.t,count=24)


if __name__=="__main__":
    unittest.main()
