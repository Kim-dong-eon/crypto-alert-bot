from datetime import date, time
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from config.overlap_settings import BASES
from run_ob_cisd_alerts import PERP_BASES, perp_tracks, scan_all, status
from src.cash_ob_cisd import ASIAN_FEED_DELAY, cash_intraday, closed_prices, four_hour_history
from src.cash_weekly import HONG_KONG, NEW_YORK, at, slots
from src.ict_engine import Bar, TF_MS
from src.ob_cisd_alerts import TRACKS, four_hour_panel, upper_zones


def vendor(market, venue, day, *, omit=None):
    start = at(day, venue.regular[0][0], venue)
    end = at(day, venue.regular[-1][1], venue)
    stamps = [op//1000 for op in market if op!=omit]
    return {'timestamp':stamps,'meta':{'regularMarketTime':end//1000,
            'tradingPeriods':[[{'start':start//1000,'end':end//1000}]]},
            'indicators':{'quote':[{'open':[100]*len(stamps),'high':[104]*len(stamps),
                'low':[99]*len(stamps),'close':[103]*len(stamps),'volume':[10]*len(stamps)}]}}


class OBOperationTests(TestCase):
    def test_four_hour_atr_pivot_and_inclusive_breakout_volume(self):
        four = TF_MS['4h']
        candles = [(100, 100.5, 99.7, 100.2, 100)] * 20
        candles.extend(((100.2,104,100.1,103.8,100), (102,102.4,100.0,101,100)))
        def series(width, volume):
            values = [*candles, (100.8,105,100.6,104.5,volume)]
            return [(Bar(i*width,*bar), (i+1)*width) for i, bar in enumerate(values)]

        self.assertEqual(list(upper_zones(series(four,120)[:-1], '4h')), [])
        self.assertEqual(list(upper_zones(series(four,119.99), '4h')), [])
        [zone] = list(upper_zones(series(four,120), '4h'))
        self.assertEqual((zone['formed'], zone['formation']['pivot'], zone['formation']['breakoutVolume']),
                         (23*four, 104, 1.2))
        for tf in ('1d','1w'):
            [existing] = list(upper_zones(series(TF_MS[tf], 100), tf))
            self.assertNotIn('breakoutVolume', existing['formation'])

    def test_four_hour_picture_uses_only_known_fives_and_does_not_move_last_close(self):
        size, five = TF_MS['4h'], TF_MS['5m']
        upper = [(Bar(0,100,106,95,102,10),size)]
        lower = [
            (Bar(size,102,104,101,103,1),size+five),
            (Bar(size+five,103,108,98,107,1),size+2*five),
            (Bar(size+2*five,107,150,94,130,1),size+3*five),
        ]
        at_close = size+2*five
        panel = four_hour_panel(upper,lower,at_close)
        self.assertEqual(panel['partial'],[size,at_close,102,108,98,107])
        self.assertEqual(panel['stamp'],size)
        self.assertEqual(len(panel['bars']),1)
        self.assertNotIn('partial',four_hour_panel(upper,lower[1:],at_close))
        self.assertNotIn('partial',four_hour_panel(upper,lower,size))

    def test_four_hour_picture_respects_a_native_market_lunch_break(self):
        five = TF_MS['5m']
        upper = [(Bar(0,100,106,95,102,10),five)]
        slots = [(3*five,4*five),(6*five,7*five),(7*five,8*five)]
        lower = [(Bar(op,100,108,99,105,1),end) for op,end in slots]
        panel = four_hour_panel(upper,lower,7*five,slots)
        self.assertEqual(panel['partial'],[3*five,7*five,100,108,99,105])
        self.assertNotIn('partial',four_hour_panel(upper,lower[1:],7*five,slots))

    def test_legacy_send_is_blocked_in_actions(self):
        from run_ict_overlap import main
        with patch.dict('os.environ',{'GITHUB_ACTIONS':'true'}), redirect_stderr(StringIO()), \
             patch('run_ict_overlap.HistoricalMarket') as market:
            with self.assertRaises(SystemExit) as caught:
                main(['--send'])
        self.assertEqual(caught.exception.code,2)
        market.assert_not_called()

    def test_native_incomplete_candle_and_unobserved_contact_never_qualify(self):
        day = date(2026,11,25)
        market = list(slots(day,NEW_YORK,width=TF_MS['5m']))
        cut = market[47][1]
        price = vendor([op for op,_ in market],NEW_YORK,day)
        fives,hours,full,fours,*_ = closed_prices(price,NEW_YORK,cut)
        self.assertEqual(len(fives),48)
        self.assertEqual(len(full),4)
        self.assertEqual(fours[0][1],cut)
        self.assertEqual(hours[-1][1],cut)
        self.assertTrue(all(bar.timestamp<cut for bar,_ in fives))
        price = vendor([op for op,_ in market],NEW_YORK,day,omit=market[4][0])
        self.assertEqual(closed_prices(price,NEW_YORK,cut)[0],[])

    def test_delayed_native_feed_waits_for_published_session(self):
        day = date(2026,11,25)
        opened = at(day,time(9,30),HONG_KONG)
        with patch('src.cash_ob_cisd.reply') as fetch:
            result = cash_intraday('9992.HK',Path('.'),opened+ASIAN_FEED_DELAY+TF_MS['5m']-1)
        fetch.assert_not_called()
        self.assertEqual(result['4h']['status'],'waiting_session')

    def test_hong_kong_historical_upper_candle_matches_5m_aggregation(self):
        day, later = date(2026,11,25), date(2026,11,26)
        market = list(slots(day,HONG_KONG,width=TF_MS['5m']))
        price = vendor([op for op,_ in market],HONG_KONG,day)
        exact = closed_prices(price,HONG_KONG,market[-1][1])[3][0]
        native = [at(day,t,HONG_KONG) for t in (time(9,30),time(10,30),time(11,30),
                                                   time(12,30),time(13,30),time(14,30),time(15,30))]
        hourly = four_hour_history(vendor(native,HONG_KONG,day),HONG_KONG,later)[0]
        self.assertEqual(hourly[1],exact[1])
        self.assertEqual(exact[1],at(day,time(14,30),HONG_KONG))
        self.assertEqual(hourly[0].timestamp,exact[0].timestamp)

    def test_daily_perp_confirmation_uses_closed_hour_and_5m_first_touch(self):
        day = TF_MS['1d']
        now = 30*day+TF_MS['1h']
        instrument = {'symbol':'BTCUSDT','baseCoin':'BTC','priceMultiplier':'0.1'}
        def frame(symbol,tf,at_time):
            size = TF_MS[tf]
            end = at_time//size*size
            return [Bar(end-offset*size,100,104,99,103,10) for offset in reversed(range(1,25))]
        market = SimpleNamespace(frame=frame,public=SimpleNamespace(frame=frame))
        def inspect(instrument,frames,instant,*,tf,resolve_touch):
            if tf=='1d':
                opening = instant-TF_MS['1h']
                self.assertEqual(resolve_touch(opening,{'lo':99,'hi':101}),opening+TF_MS['5m'])
            return []
        with patch('run_ob_cisd_alerts.scan_perp', side_effect=inspect) as scan:
            result = perp_tracks(market,instrument,now)
        self.assertEqual(result['tracks']['1d']['status'],'checked')
        self.assertEqual(result['tracks']['1w']['status'],'waiting_close')
        self.assertEqual([call.kwargs['tf'] for call in scan.call_args_list],['4h','1d'])

    def test_all_markets_are_routed_to_three_photo_tracks(self):
        market = SimpleNamespace(cache=Path('.'),instruments=Mock(return_value=[]))
        chosen = [{'symbol':base+'USDT','baseCoin':base} for base in PERP_BASES]
        def item(symbol, source):
            return {'symbol':symbol,'source':source,'tracks':{tf:status('checked',[{'id':symbol+'/'+tf}]) for tf in TRACKS}}
        cash = {base:item(base,'cash') for base in BASES if base not in PERP_BASES}
        photo = Mock()
        ledger = Mock()
        with patch('run_ob_cisd_alerts.select_instruments',return_value=chosen), \
             patch('run_ob_cisd_alerts.scan_cash_setups',return_value=cash), \
             patch('run_ob_cisd_alerts.perp_tracks',side_effect=lambda _,instrument,now:item(instrument['symbol'],'bitget')), \
             patch('run_ob_cisd_alerts.deliver_ob_photos',return_value={'sent':29}) as deliver:
            report = scan_all(market,ledger,photo,0,Path('.'))
        self.assertEqual(report['strategy'],'ob_cisd_only')
        self.assertEqual(set(report['markets']),set(BASES))
        self.assertEqual([call.kwargs['tf'] for call in deliver.call_args_list],list(TRACKS))
        self.assertTrue(all(len(call.args[0])==29 and call.args[2] is photo for call in deliver.call_args_list))
