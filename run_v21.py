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

from v21_engine import oneasset, phase, dst

MARKETS = dict(BTC=None, XAU="GC=F", QQQ="NQ=F", XPT="PL=F",
               MINIMAX="0100.HK", ZHIPU="2513.HK", ZHONGJI="3308.HK",
               ASML="ASML.AS", ZEC=None, MU="MU")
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


def candles(symbol, t, count=2304):
    rows = {}
    end = t + 300
    for _ in range(4):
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


def reference(feed, t):
    for host in ["query1", "query2"]:
        try:
            d = get(f"https://{host}.finance.yahoo.com/v8/finance/chart/{feed}",
                    **{"range":"1mo","interval":"5m"})["chart"]["result"][0]
            q = d["indicators"]["quote"][0]["volume"]
            # Last native candle may still be forming on a delayed feed.
            if d["meta"].get("regularMarketTime",0) < t-1:
                raise FeedError("delayed or closed "+feed)
            return {k:v for k,v in zip(d["timestamp"], q)
                    if k % 300 == 0 and k < t and v is not None and v>=0}
        except (requests.RequestException, KeyError, TypeError, IndexError, FeedError) as exc:
            last = exc
    raise last


def filters(model, body, recent, prev):
    return ((model != "Break" or body >= .5-1e-10)
            and (model == "Bounce" or recent > prev))


def select(sym, t, x, y, live, charts=None):
    if x[-1,0] != t or y[-1,0] != t or not live[-2]:
        raise FeedError("missing closed bar")
    recent, prev = y[-13:-1,6].sum(), y[-25:-13,6].sum()
    hits = []
    for ts,f,m,s,p,stop,v,extra,rr in oneasset(x,live,y,sym,t,charts):
        if ts != t:
            continue
        a = x[-(2 if f == -3600 else 4):-1]
        body = s*(a[-1,4]-a[0,1])/max(1e-12,a[:,2].max()-a[:,3].min())
        if not filters(m,body,recent,prev):
            continue
        e = y[-1,1]
        risk = abs(p-stop)/p
        sl, tp = e*(1-s*risk), e*(1+s*rr*risk)
        if min(sl,tp) <= 0 or y[-1,3] <= min(sl,tp) or y[-1,2] >= max(sl,tp):
            continue
        hits.append((s,f,m,e,sl,tp,rr,v,body,recent,prev,extra))
    if len({h[0] for h in hits}) == 1:
        return hits[0]


def message(sym,t,hit):
    s,f,m,e,sl,tp,rr,v,body,q,prev,extra = hit
    stamp = datetime.fromtimestamp(t,KST)
    label = {"Bounce":"BOX 반등","Break":"BOX 돌파","FVG":"FVG 되돌림"}[m]
    session = dict(A="아시아",E="유럽",U="미국 본장",P="미국 장전",L="미국 장후")[phase(t,sym)]
    h = t%86400/3600
    us,ue,eu,ee = dst(datetime.fromtimestamp(t,timezone.utc).year)
    if sym in ("MINIMAX","ZHIPU","ZHONGJI"):
        opening = 1.5<h<=2.5 or 5<h<=6
    elif sym in ("QQQ","MU"):
        opening = 9.5<h-5+(us<=t<ue)<=10.5
    else:
        opening = h<=1 or 8<h+(eu<=t<ee)<=9 or 9.5<h-5+(us<=t<ue)<=10.5
    tf = "4H → 15분" if f == -14400 else "1H → 5분"
    feed = MARKETS[sym] or "Bitget"
    detail = f" · 몸통 {body:.1%}" if m=="Break" else ""
    if m=="Bounce":
        detail = f" · 접촉 {extra:.2f}배"
    return (f"[V2.1] {sym}USDT {'롱' if s==1 else '숏'} | {label} {rr}R\n"
            f"{stamp:%m/%d %H:%M} KST 마감 · {session}{' 첫 1시간' if opening else ''} · {tf}\n"
            f"Bitget 기준가 {e:.8g} · 손절 {sl:.8g} · 목표 {tp:.8g}\n"
            f"1R {abs(e-sl):.6g} · 거래량 {feed} {v:.2f}배{detail}\n"
            f"Bitget 거래대금 이전 → 최근 60분 {prev:,.0f} → {q:,.0f} USDT\n"
            "수동 판단용 · 실제 거래소 가격과 손익비 재확인")


def scan(sym,t):
    try:
        feed = MARKETS[sym]
        ref = reference(feed,t) if feed else None
        if feed and t-300 not in ref:
            raise FeedError("missing volume "+feed)
        y = candles(sym,t)
        x = y[:,:6].copy()
        x[-1,2:5] = x[-1,1]
        x[-1,5] = 0
        live = x[:,0]<t
        if feed:
            live = np.array([k in ref for k in x[:,0]])
            x[:,5] = [ref.get(k,0) for k in x[:,0]]
        charts = {}
        hit = select(sym,t,x,y,live,charts)
        if not hit:
            return True, None
        from v21_chart import render
        side, f, model = hit[:3]
        chart = charts[t,f,model,side]
        photo = render(sym,t,hit,chart,feed or "Bitget")
        return True, (message(sym,t,hit),photo)
    except (requests.RequestException,FeedError,KeyError,TypeError,IndexError,ValueError) as exc:
        return False, str(exc) if isinstance(exc,FeedError) else type(exc).__name__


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
    return bool(phase(t,sym)) and t-state.get(sym,0)>3600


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
