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
               ASML="ASML.AS", ZEC=None, MU="MU",
               LLY="LLY", KUAISHOU="1024.HK", MEDIATEK="2454.TW")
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


MULTIPLIER = {"GC=F":100, "PL=F":50, "NQ=F":20}


def currency(feed):
    if not feed:
        return "USDT"
    if feed.endswith(".TW"):
        return "TWD"
    return "HKD" if feed.endswith(".HK") else "EUR" if feed=="ASML.AS" else "USD"


def native_bars(d, feed, t):
    meta = d["meta"]
    if meta.get("currency") != currency(feed) or meta.get("symbol") != feed:
        raise FeedError("unexpected instrument or currency "+feed)
    if meta.get("regularMarketTime",0) < t-1:
        raise FeedError("delayed or closed "+feed)
    q = d["indicators"]["quote"][0]
    bars = {}
    for i,(k,v) in enumerate(zip(d["timestamp"],q["volume"])):
        if k%300 or k>=t or v is None or not np.isfinite(v) or v<0:
            continue
        prices = [q[field][i] for field in ("high","low","close")]
        value = np.nan
        if all(a is not None and np.isfinite(a) and a>0 for a in prices):
            high,low,close = prices
            if low<=close<=high:
                value = sum(prices)/3*v*MULTIPLIER.get(feed,1)
        bars[k]=(v,value)
    return bars


def native_totals(ref,feed,t):
    # Compare adjacent sets of twelve closed trading bars, never zero-fill gaps.
    from zoneinfo import ZoneInfo
    if feed.endswith(".HK"):
        zone, breaks = "Asia/Hong_Kong", {(720,780),(960,570)}
    elif feed=="ASML.AS":
        zone, breaks = "Europe/Amsterdam", {(1050,540)}
    elif feed.endswith(".TW"):
        zone, breaks = "Asia/Taipei", {(810,540)}
    elif feed in ("MU","LLY"):
        zone, breaks = "America/New_York", {(960,570)}
    else:
        zone, breaks = "America/New_York", {(1020,1080)}
    tz = ZoneInfo(zone)
    def minute(k):
        d = datetime.fromtimestamp(k,tz)
        return d.hour*60+d.minute
    times = sorted(k for k in ref if k<t and
                   not (feed.endswith(".HK") and minute(k)>=960) and
                   not (feed.endswith(".TW") and minute(k)>=810))[-24:]
    missing = (np.nan,np.nan)
    if len(times)!=24 or times[-1]!=t-300:
        return missing
    for a,b in zip(times,times[1:]):
        if b-a==300:
            continue
        pair = (minute(a+300),minute(b))
        if pair not in breaks or b-a>4*86400 or (pair==(720,780) and b-a!=3900):
            return missing
    values = [ref[k][1] for k in times]
    if not np.isfinite(values).all():
        return missing
    return sum(values[12:]),sum(values[:12])


def reference(feed, t):
    for host in ["query1", "query2"]:
        try:
            d = get(f"https://{host}.finance.yahoo.com/v8/finance/chart/{feed}",
                    **{"range":"1mo","interval":"5m"})["chart"]["result"][0]
            return native_bars(d,feed,t)
        except (requests.RequestException, KeyError, TypeError, IndexError, FeedError) as exc:
            last = exc
    raise last


def filters(model, body, recent, prev):
    return ((model != "Break" or body >= .5-1e-10)
            and (model == "Bounce" or recent > prev))


def select(sym, t, x, y, live, charts=None, totals=None):
    if x[-1,0] != t or y[-1,0] != t or not live[-2]:
        raise FeedError("missing closed bar")
    if MARKETS[sym]:
        recent, prev = totals if totals is not None else (np.nan,np.nan)
    else:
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
    if sym in ("MINIMAX","ZHIPU","ZHONGJI","KUAISHOU"):
        opening = 1.5<h<=2.5 or 5<h<=6
    elif sym=="MEDIATEK":
        opening = 1<h<=2
    elif sym in ("QQQ","MU","LLY"):
        opening = 9.5<h-5+(us<=t<ue)<=10.5
    else:
        opening = h<=1 or 8<h+(eu<=t<ee)<=9 or 9.5<h-5+(us<=t<ue)<=10.5
    tf = "4H → 15분" if f == -14400 else "1H → 5분"
    feed = MARKETS[sym] or "Bitget"
    detail = f" · 몸통 {body:.1%}" if m=="Break" else ""
    if m=="Bounce":
        detail = f" · 접촉 {extra:.2f}배"
    source = feed+" 추정" if MARKETS[sym] else "Bitget"
    amount = (f"{prev:,.0f} → {q:,.0f} {currency(MARKETS[sym])}"
              if np.isfinite([prev,q]).all() else "자료 부족 · 반등 필터 제외")
    return (f"[V2.1-C] {sym}USDT {'롱' if s==1 else '숏'} | {label} {rr}R\n"
            f"{stamp:%m/%d %H:%M} KST 마감 · {session}{' 첫 1시간' if opening else ''} · {tf}\n"
            f"Bitget 기준가 {e:.8g} · 손절 {sl:.8g} · 목표 {tp:.8g}\n"
            f"1R {abs(e-sl):.6g} · 거래량 {feed} {v:.2f}배{detail}\n"
            f"{source} 거래대금 직전 → 최근 60거래분 {amount}\n"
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
        totals = None
        if feed:
            live = np.array([k in ref for k in x[:,0]])
            x[:,5] = [ref.get(k,(0,0))[0] for k in x[:,0]]
            totals = native_totals(ref,feed,t)
            if not np.isfinite(totals).all():
                print(sym,feed,"incomplete turnover: Bounce only")
            else:
                print(sym,feed,"native HLC3 turnover",currency(feed))
        charts = {}
        hit = select(sym,t,x,y,live,charts,totals)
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
