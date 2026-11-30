"""Scan the three OB/CISD setups and deliver only their Telegram photos."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import json
import os
from pathlib import Path
import time

import requests

from config.overlap_settings import BASES, CRYPTO_BASES, DIVERSIFIER_BASES
from src.cash_ob_cisd import scan_cash_setups
from src.cash_weekly import CASH_BASES
from src.ict_engine import TF_MS, frame_open
from src.ict_notices import single_writer
from src.ob_cisd_alerts import NOTICE_AGE, TRACKS, scan_perp
from src.overlap_delivery import OverlapLedger
from src.overlap_market import select_instruments
from src.overlap_telegram import TelegramMedia
from src.review_history import HistoricalMarket, weekly_from_daily
from src.weekly_ob_delivery import deliver_ob_photos, first_touch


ROOT = Path(__file__).resolve().parent
PERP_BASES = (*CRYPTO_BASES, *DIVERSIFIER_BASES)
ERRORS = (OSError, requests.RequestException, ValueError, KeyError, TypeError, IndexError, ArithmeticError)
TITLES = {'4h':'4시간봉→5분봉', '1d':'일봉→1시간봉', '1w':'주봉→4시간봉'}
LABELS = {'checked':'검사 완료', 'waiting_close':'다음 마감 대기', 'waiting_session':'정규장 마감 대기',
          'data_unavailable':'시세 확인 보류', 'warming_up':'상위봉 이력 누적 중'}


def status(name, events=(), error=None):
    result = {'status':name, 'events':list(events)}
    if error is not None:
        result['error'] = type(error).__name__
    return result


def perp_tracks(market, instrument, now):
    symbol = instrument['symbol']
    frames, failures, tracks = {}, {}, {}
    for upper, (lower, _) in TRACKS.items():
        if now-frame_open(now,lower)>=NOTICE_AGE:
            tracks[upper] = status('waiting_close')
            continue
        for tf in (upper,lower):
            if tf in frames or tf in failures:
                continue
            try:
                if tf=='1w' and '1d' in frames:
                    frames[tf] = weekly_from_daily(frames['1d'],now)
                elif tf in ('5m','1h','4h'):
                    frames[tf] = market.public.frame(symbol,tf,now)
                else:
                    frames[tf] = market.frame(symbol,tf,now)
            except ERRORS as error:
                failures[tf] = error
        failure = failures.get(upper) or failures.get(lower)
        if failure is not None:
            tracks[upper] = status('data_unavailable',error=failure)
            continue
        if len(frames[upper])<21:
            tracks[upper] = status('warming_up')
            continue
        if not frames[lower] or frames[lower][-1].timestamp+TF_MS[lower]!=frame_open(now,lower):
            tracks[upper] = status('data_unavailable')
            continue
        resolve = None
        if lower!='5m':
            def resolve(opening, zone):
                return first_touch(market,symbol,frames.get('5m',()),opening,zone,duration=TF_MS[lower])
        try:
            tracks[upper] = status('checked',scan_perp(instrument,frames,now,tf=upper,resolve_touch=resolve))
        except ERRORS as error:
            tracks[upper] = status('data_unavailable',error=error)
    return {'symbol':symbol+'.P','source':'bitget','tracks':tracks}


def scan_all(market, ledger, sender, now, charts, *, preview=False):
    with ThreadPoolExecutor(max_workers=1) as pool:
        stock_bases = [base for base in BASES if base in CASH_BASES]
        pending = pool.submit(scan_cash_setups,stock_bases,market.cache,now)
        try:
            perps = {entry['baseCoin']:entry for entry in select_instruments(market.instruments(),PERP_BASES)}
        except ERRORS:
            perps = {}
        markets = {}
        for base in PERP_BASES:
            if base in perps:
                markets[base] = perp_tracks(market,perps[base],now)
            else:
                markets[base] = {'symbol':base,'source':'bitget',
                                 'tracks':{tf:status('data_unavailable') for tf in TRACKS}}
        markets.update(pending.result())

    deliveries, counts = {}, {}
    for tf in TRACKS:
        rows = [entry['tracks'][tf] for entry in markets.values()]
        counts[tf] = dict(Counter(row['status'] for row in rows))
        events = [event for item in rows for event in item['events']]
        deliveries[tf] = deliver_ob_photos(events,ledger,sender,int(time.time()*1000),charts,tf=tf,preview=preview)
    return {'as_of':now,'mode':'send' if sender else 'preview','strategy':'ob_cisd_only',
            'markets':markets,'coverage':counts,'delivery':deliveries}


def summarize(report):
    rows = ['## OB · CISD 사진 알림', '', '| 조합 | 등록 | 검사 완료 | 마감 대기 | 이력 준비 중 | 시세 보류 | 발송 |',
            '|---|---:|---:|---:|---:|---:|---:|']
    for tf, title in TITLES.items():
        count = report['coverage'][tf]
        waiting = count.get('waiting_close',0)+count.get('waiting_session',0)
        rows.append(f"| {title} | {len(report['markets'])} | {count.get('checked',0)} | {waiting} | "
                    f"{count.get('warming_up',0)} | {count.get('data_unavailable',0)} | {report['delivery'][tf]['sent']} |")
    rows.extend(('', '| 등록 종목 | 시세 | 4시간→5분 | 일봉→1시간 | 주봉→4시간 |', '|---|---|---|---|---|'))
    for base in BASES:
        entry = report['markets'][base]
        states = [LABELS[entry['tracks'][tf]['status']] for tf in TITLES]
        rows.append('| '+' | '.join((base,entry['symbol'],*states))+' |')
    return '\n'.join(rows)+'\n'


def main():
    parser = argparse.ArgumentParser(description='29종목 OB · CISD 사진 알림')
    parser.add_argument('--send',action='store_true')
    parser.add_argument('--state',type=Path,required=True)
    parser.add_argument('--snapshot',type=Path,required=True)
    args = parser.parse_args()
    sender = None
    if args.send:
        media = TelegramMedia(os.getenv('TELEGRAM_BOT_TOKEN'),os.getenv('TELEGRAM_CHAT_ID'),min_interval=3.1)
        sender = media.send_images
    market = HistoricalMarket(ROOT/'runtime/ict_overlap/cache/structure')
    now = int(time.time()*1000)
    with single_writer(args.state.with_suffix('.lock')) if sender else nullcontext():
        ledger = OverlapLedger(args.state)
        report = scan_all(market,ledger,sender,now,args.snapshot.parent/'charts',preview=not args.send)
    args.snapshot.parent.mkdir(parents=True,exist_ok=True)
    args.snapshot.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    summary = summarize(report)
    print(summary.split('\n\n| 등록 종목')[0],flush=True)
    if os.getenv('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'],'a',encoding='utf-8') as handle:
            handle.write(summary)
    print('CISD_ONLY',len(report['markets']),report['mode'],report['coverage'],report['delivery'],flush=True)
    return int(any(row['failed'] for row in report['delivery'].values()))


if __name__=='__main__':
    raise SystemExit(main())
