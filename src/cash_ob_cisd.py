"""OB alerts from closed candles on the original stock and ETF listings."""

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

from src.cash_weekly import (ASIAN, aggregate, cached, cash_weekly, local_day, preserve,
                             quote_rows, reply, sessions, slots, venue_for, weekly_history)
from src.ict_engine import TF_MS
from src.ob_cisd_alerts import NOTICE_AGE, enters, scan_ob_cisd


FIVE, HOUR = TF_MS['5m'], TF_MS['1h']
ASIAN_FEED_DELAY = 3 * FIVE


def trading_cutoff(market, now):
    return next((end for _, end in reversed(market) if 0 <= now-end < NOTICE_AGE), None)


def hours_for_open(market):
    hours = defaultdict(list)
    if market:
        first = market[0][0]
        for item in market:
            hours[(item[0]-first)//HOUR].append(item)
    return list(hours.values())


def closed_prices(price, venue, now):
    raw, exchange = quote_rows(price), sessions(price, venue)
    published = max(max(price['timestamp']), price['meta'].get('regularMarketTime', 0))*1000
    as_of = min(now, published)
    fives, hours, full_hours, four_hours, pieces, complete_days = [], [], set(), [], {}, set()
    for day, bounds in sorted(exchange.items()):
        market = list(slots(day, venue, *bounds, width=FIVE))
        known = [(op, close) for op, close in market if close <= as_of]
        if not known:
            continue
        if any(op not in raw for op, _ in known):
            # A later candle cannot prove first contact across an unseen interval.
            fives, hours, full_hours, pieces = [], [], set(), {}
            continue
        fives.extend((raw[op], close) for op, close in known)
        for chunk in hours_for_open(market):
            if chunk[-1][1] > as_of:
                break
            parts = [(raw[op], close) for op, close in chunk]
            opening = chunk[0][0]
            hours.append(aggregate(parts, opening))
            pieces[opening] = parts
            if len(chunk)==12 and all(end-op == FIVE for op,end in chunk):
                full_hours.add(opening)
        if len(known)>=48:
            chunk = known[:48]
            four_hours.append(aggregate([(raw[op], close) for op, close in chunk], chunk[0][0]))
            complete_days.add(day)
    return fives, hours, full_hours, four_hours, pieces, exchange, complete_days


def four_hour_history(payload, venue, today):
    raw = quote_rows(payload)
    result = []
    for day, bounds in sorted(sessions(payload, venue).items()):
        if day >= today:
            break
        regular = list(slots(day, venue, *bounds, width=FIVE))
        if len(regular)<48:
            continue
        chunks = hours_for_open(regular[:48])
        # Native 60m candles are aligned to the regular-session open, even
        # when the afternoon session resumes partway through a clock hour.
        market_open = regular[0][0]
        anchors = [market_open + ((chunk[0][0]-market_open)//HOUR)*HOUR for chunk in chunks]
        if any(anchor not in raw for anchor in anchors):
            continue
        result.append(aggregate([(raw[anchor], chunk[-1][1]) for anchor, chunk in zip(anchors, chunks)], market_open))
    return result


def cash_intraday(ticker, cache, now):
    venue = venue_for(ticker)
    # The native Hong Kong and Shanghai quotes arrive 15 minutes after the
    # exchange clock. Use the delayed calendar and still require closed data.
    delay = 0 if venue.currency=='USD' else ASIAN_FEED_DELAY
    market_now = now-delay
    today = local_day(now, venue)
    regular = list(slots(today, venue, width=FIVE))
    cutoff = trading_cutoff(regular, market_now) if today.weekday()<5 else None
    def waiting():
        return {'status':'waiting_session', 'events':[]}
    if cutoff is None:
        return {tf:waiting() for tf in ('4h','1d')}
    path = Path(cache)/'cash-weekly'
    path.mkdir(parents=True, exist_ok=True)
    five_path = path/f'{ticker}-5m.json'
    daily_path = path/f'{ticker}-daily.json'
    hour_path = path/f'{ticker}-60m.json'
    day_key = today.isoformat()
    with requests.Session() as session:
        session.trust_env = False
        session.headers.update({'User-Agent':'Mozilla/5.0','Accept':'application/json'})
        stored = cached(five_path, cutoff)
        price = stored or reply(session, ticker, '5m', range='1mo')
        fives, hours, full_hours, recent_four, pieces, exchange, complete_days = closed_prices(price, venue, market_now)
        bounds = exchange.get(today)
        if bounds is None:
            return {tf:waiting() for tf in ('4h','1d')}
        market = list(slots(today,venue,*bounds,width=FIVE))
        actual_cutoff = trading_cutoff(market, market_now)
        if actual_cutoff is None:
            return {tf:waiting() for tf in ('4h','1d')}
        if not fives or fives[-1][1]!=actual_cutoff:
            return {tf:{'status':'data_unavailable','events':[]} for tf in ('4h','1d')}
        if stored is None:
            preserve(five_path, cutoff, price)

        daily = cached(daily_path, day_key)
        if daily is None:
            daily = reply(session, ticker, '1d', range='5y')
            preserve(daily_path, day_key, daily)
        _, days = weekly_history(daily, venue, exchange, market_now)
        # Promote the current daily bar only when the regular session and all
        # its underlying candles are complete. The daily API can lag intraday.
        if market and market[-1][1]<=market_now:
            days = [(bar, closed) for bar, closed in days if local_day(bar.timestamp, venue)<today]
            opening = market[0][0]
            if fives[-1][1]==market[-1][1]:
                session_bars = [(bar, closed) for bar, closed in fives if bar.timestamp>=opening]
                if len(session_bars)==len(market):
                    days.append(aggregate(session_bars, opening))

        shared = dict(source=f'원본 주식·ETF · {venue.currency}', unit=venue.currency, digits=2,
                      long_only=venue.currency=='CNY', prehistory=days, notice_age=NOTICE_AGE+delay)
        result = {'4h':waiting(), '1d':waiting()}
        closes = [group[-1][1] for group in hours_for_open(market) if len(group)==12]
        valid_hour = next((close for close in reversed(closes) if 0<=market_now-close<NOTICE_AGE), None)
        if valid_hour is not None:
            if not any(b.timestamp in full_hours and cl==valid_hour for b,cl in hours):
                result['1d']['status'] = 'data_unavailable'
            elif len(days)<21:
                result['1d']['status'] = 'warming_up'
            else:
                def exact_contact(opening, zone):
                    return next((close for bar,close in pieces[opening] if bar.volume>0 and enters(bar,zone)), None)
                hits = scan_ob_cisd(ticker,days,hours,'1d',now,full_starts=full_hours,
                                    resolve_touch=exact_contact, history_start=fives[0][0].timestamp, **shared)
                result['1d'] = {'status':'checked','events':hits}

        try:
            older = cached(hour_path, day_key)
            if older is None:
                older = reply(session, ticker, '60m', range='1y')
                preserve(hour_path, day_key, older)
            upper = [row for row in four_hour_history(older,venue,today)
                     if local_day(row[0].timestamp,venue) not in complete_days] + recent_four
            upper.sort(key=lambda row:row[0].timestamp)
            if len(upper)<21:
                result['4h']['status'] = 'warming_up'
            else:
                events = scan_ob_cisd(ticker,upper[-240:],fives,'4h',now,
                                      history_start=fives[0][0].timestamp, chart_session=market, **shared)
                result['4h'] = {'status':'checked','events':events}
        except (OSError, requests.RequestException, ValueError, KeyError, TypeError, IndexError) as error:
            result['4h'] = {'status':'data_unavailable','events':[],'error':type(error).__name__}
        return result


def scan_cash_setups(bases, cache, now):
    def scan(base):
        ticker = ASIAN.get(base,base)
        unavailable = lambda error: {'status':'data_unavailable','events':[],'error':type(error).__name__}
        try:
            tracks = cash_intraday(ticker,cache,now)
        except (OSError, requests.RequestException, ValueError, KeyError, TypeError, IndexError) as error:
            tracks = {tf:unavailable(error) for tf in ('4h','1d')}
        try:
            tracks['1w'] = cash_weekly(base,cache,now)
        except (OSError, requests.RequestException, ValueError, KeyError, TypeError, IndexError) as error:
            tracks['1w'] = unavailable(error)
        return {'symbol':ticker,'source':'cash','tracks':tracks}

    with ThreadPoolExecutor(max_workers=8) as workers:
        return dict(zip(bases,workers.map(scan,bases)))
