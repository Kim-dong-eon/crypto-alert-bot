"""Manual trading alerts. No account access or order API."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import time

import numpy as np
import requests
from dotenv import load_dotenv

from v21_engine import generate, rebounds, dst, hol, early

MARKETS = dict(BTC="Binance BTCUSDT 무기한", ZEC="Binance ZECUSDT 무기한",
               XAU="COMEX 금 GC=F", XPT="NYMEX 백금 PL=F", QQQ="미국 QQQ 현물 ETF",
               MINIMAX="홍콩 0100.HK", ZHIPU="홍콩 2513.HK", ZHONGJI="홍콩 3308.HK",
               ASML="암스테르담 ASML.AS", MU="미국 MU 현물", LLY="미국 LLY 현물",
               KUAISHOU="홍콩 1024.HK", MEDIATEK="대만 2454.TW")
KST = timezone(timedelta(hours=9))
STATE = Path("alert_state/v21.json")


class FeedError(Exception):
    pass


def get(url, **params):
    r = requests.get(url, params=params, timeout=(5, 10),
                     headers={"User-Agent": "Mozilla/5.0 (compatible; MarketAlerts/2.1)"})
    if not r.ok:
        raise FeedError(f"{r.url.split('/')[2]} HTTP {r.status_code}")
    return r.json()


def candles(symbol, t, count=7200):
    rows = {}
    end = t + 300
    for _ in range(9):
        params = dict(symbol=symbol+"USDT", interval="5m")
        if rows:
            params["endTime"] = end*1000-1
        data = get("https://api.bitget.com/api/v3/market/candles",
                   category="USDT-FUTURES", **params, limit=1000).get("data")
        if not data:
            break
        for r in data:
            ts = int(r[0]) // 1000
            if ts <= t:
                rows[ts] = [ts, *map(float, r[1:6]), float(r[6])]
        if not rows or len(rows) >= count+1 or min(rows) >= end:
            break
        end = min(rows)
    times = range(t-count*300, t+1, 300)
    if not all(k in rows for k in times):
        raise FeedError("Bitget"+" incomplete 5m data")
    a = np.array([rows[k] for k in times])
    if not np.isfinite(a).all() or (a[:,1:5]<=0).any() or (a[:,5:]<0).any():
        raise FeedError("invalid price/volume")
    return a


HK={'MINIMAX','ZHIPU','ZHONGJI','KUAISHOU'}
LABEL={'Bounce':'BOX 반등','Flex':'가변 BOX 반등','Break':'BOX 돌파','FVG':'FVG 되돌림'}

def session(sym,t):
    day=datetime.fromtimestamp(t,timezone.utc)
    if day.weekday()>=5:
        return None
    us,ue,eu,ee=dst(day.year)
    m=t%86400//60
    if sym in HK:
        if 240<m<=300:
            return None
        market,elapsed,limit='홍콩',m-90-60*int(m>300),330
    elif sym=='MEDIATEK':
        market,elapsed,limit='대만',m-60,270
    elif sym=='ASML':
        market,elapsed,limit='암스테르담',m-480+60*int(eu<=t<ee),510
    else:
        date=day.strftime('%Y%m%d')
        if date in hol:
            return None
        market,elapsed,limit='미국',m-870+60*int(us<=t<ue),210 if date in early else 390
    if 0<elapsed<=limit:
        return market,elapsed

def select(sym,t,y,charts):
    info=session(sym,t)
    if not info or y[-1,0]!=t:
        return
    x=y[:,:6].copy()
    x[-1,2:5]=x[-1,1]
    x[-1,5]=0
    events=[]
    if info[1]<=180:
        events.extend(generate(x,charts))
    if info[1]>120:
        events.extend(rebounds(x,charts))
    hits=[]
    for f,model,side,e,sl in events:
        ctx=charts[t,f,model,side]
        _,o,h,l,c,_=ctx['bars'][-1]
        body=side*(c-o)/max(h-l,1e-12)
        if model=='Break' and body<.5-1e-10:
            continue
        tp=e+4*(e-sl)
        if min(sl,tp)<=0 or y[-1,3]<=min(sl,tp) or y[-1,2]>=max(sl,tp):
            continue
        hits.append((side,f,model,e,sl,tp,4,body))
    if len({h[0] for h in hits})==1:
        return min(hits,key=lambda h:(['FVG','Break','Bounce','Flex'].index(h[2]),h[1]))

def guide(sym,model,ctx):
    feed=MARKETS[sym]
    small=ctx['small']
    touch=model in ('Bounce','Flex')
    index=ctx['first'] if touch else -1
    start=int(ctx['bars'][index,0])
    stamp=datetime.fromtimestamp(start,KST).strftime('%m/%d %H:%M')+'~'+datetime.fromtimestamp(start+small,KST).strftime('%H:%M')
    candle='① 경계 접촉봉' if touch else '② 돌파 유지봉' if model=='Break' else '② 반응 확인봉'
    rule={'Break':'필수 · 유지봉 거래량이 평균보다 클 때만 검토',
          'Flex':'필수 · 접촉봉 거래량이 평균보다 클 때만 검토',
          'Bounce':'참고 · 접촉봉 평균 초과 여부 기록, 미달도 허용',
          'FVG':'참고 · 평균 초과 조건 없음. 가격 반응 우선'}[model]
    return feed,stamp,candle,rule

def message(sym,t,hit,ctx):
    side,f,model,e,sl,tp,rr,body=hit
    feed,stamp,candle,rule=guide(sym,model,ctx)
    market,m=session(sym,t)
    tf=ctx['small']//60
    name=LABEL[model]
    note=''
    if model in ('Flex','Bounce'):
        if side*(tp-(ctx['resistance'] if side==1 else ctx['support']))>=0:
            note='\n주의 · 4R 목표가가 반대 경계 구역에 닿거나 넘어감'
    elif model=='Break':
        note=f'\n유지봉 몸통 {body:.0%} · 경계 밖 마감'
    caution='지연·누락 시 확인 전 진입 보류' if model in ('Break','Flex') else '거래량은 참고용'
    return (f"[가격 신호] {sym}USDT {'롱' if side==1 else '숏'} · {name} 4R\n"
            f"{market} 개장 후 {m}거래분 · {-f//3600}H → {tf}분 · 한국시간\n"
            f"Bitget 기준 {e:,.8g} / 손절 {sl:,.8g} / 목표 {tp:,.8g}{note}\n\n"
            f"원본 거래량 직접 확인 · 자동 검증 안 함\n"
            f"☐ {feed} · {tf}분봉 · {candle}\n"
            f"☐ {stamp} KST 마감봉의 거래량 확인\n"
            f"☐ 해당 봉 제외 직전 20개 완료봉의 거래량 단순평균과 비교\n"
            f"{rule}\n{caution} · 이미 보유 중이면 중복 진입 주의")

def scan(sym,t):
    try:
        y=candles(sym,t)
        charts={}
        hit=select(sym,t,y,charts)
        if not hit:
            return True,None
        from v21_chart import render
        side,f,model=hit[:3]
        ctx=charts[t,f,model,side]
        return True,(message(sym,t,hit,ctx),render(sym,t,hit,ctx,guide(sym,model,ctx)))
    except (requests.RequestException,FeedError,KeyError,TypeError,IndexError,ValueError) as exc:
        return False,str(exc) if isinstance(exc,FeedError) else type(exc).__name__


def telegram(payload):
    text, photo = payload
    try:
        r = requests.post("https://api.telegram.org/bot"+os.environ["TELEGRAM_BOT_TOKEN"]+"/sendPhoto",
                          data=dict(chat_id=os.environ["TELEGRAM_CHAT_ID"],caption=text),
                          files={"photo":("signal.png",photo,"image/png")},
                          timeout=10, allow_redirects=False)
        return r.status_code == 200 and r.json().get("ok") is True
    except (requests.RequestException,ValueError):
        return False


def eligible(state,sym,t):
    return bool(session(sym,t)) and t-state.get(sym,0)>3600


def deliver(state,path,sym,t,text,send):
    if not eligible(state,sym,t) or not 0 <= time.time()-t < 300:
        return
    if not send:
        preview = Path("runtime/v21")
        preview.mkdir(parents=True,exist_ok=True)
        (preview/f"{sym}_{t}.png").write_bytes(text[1])
        print(text[0])
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    if not telegram(text):
        raise RuntimeError("Telegram delivery failed")
    state[sym] = t
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state,sort_keys=True,indent=2)+"\n",encoding="utf8")
    tmp.replace(path)
    print(sym,"delivered")


def main():
    load_dotenv()
    ap = argparse.ArgumentParser()
    ap.add_argument("--send", action="store_true")
    ap.add_argument("--symbol", choices=MARKETS)
    ap.add_argument("--state",type=Path,default=STATE)
    args = ap.parse_args()
    if args.send and not all(os.getenv(k) for k in ["TELEGRAM_BOT_TOKEN","TELEGRAM_CHAT_ID"]):
        raise SystemExit("Missing Telegram settings")
    state = json.loads(args.state.read_bytes()) if args.state.exists() else {}
    t = int(time.time())//300*300
    names = [s for s in MARKETS if (not args.symbol or args.symbol==s) and eligible(state,s,t)]
    print(datetime.fromtimestamp(t,KST),"eligible",names)
    if not names:
        return
    good = 0
    with ThreadPoolExecutor(5) as pool:
        tasks = {s:pool.submit(scan,s,t) for s in names}
        for s,task in tasks.items():
            ok, result = task.result()
            good += ok
            if not ok:
                print(s,"SKIP",result)
            elif result:
                deliver(state,args.state,s,t,result,args.send)
            else:
                print(s,"checked")
    if not good:
        raise SystemExit("No usable market data")


if __name__ == "__main__":
    main()
