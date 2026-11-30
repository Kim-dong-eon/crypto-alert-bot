"""Native-market weekly OB observations for configured stocks and ETFs."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from itertools import groupby
import json
import math
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests

from config.overlap_settings import BASES, CRYPTO_BASES, DIVERSIFIER_BASES
from src.ict_engine import Bar
from src.ob_cisd_alerts import MINUTE, enters, scan_ob_cisd

HALF_HOUR = 30 * MINUTE
NOTICE_AGE = 35 * MINUTE
HOSTS = ('query1.finance.yahoo.com', 'query2.finance.yahoo.com')
ASIAN = {'POPMART': '9992.HK', 'MEITUAN': '3690.HK', 'UNITREE': '688836.SS'}
CASH_BASES = frozenset(BASES) - frozenset((*CRYPTO_BASES, *DIVERSIFIER_BASES))


@dataclass(frozen=True)
class Venue:
    timezone: ZoneInfo
    currency: str
    regular: tuple


NEW_YORK = Venue(ZoneInfo('America/New_York'), 'USD', ((time(9, 30), time(16)),))
HONG_KONG = Venue(ZoneInfo('Asia/Hong_Kong'), 'HKD',
                  ((time(9, 30), time(12)), (time(13), time(16))))
SHANGHAI = Venue(ZoneInfo('Asia/Shanghai'), 'CNY',
                  ((time(9, 30), time(11, 30)), (time(13), time(15))))


def venue_for(ticker):
    return HONG_KONG if ticker.endswith('.HK') else SHANGHAI if ticker.endswith('.SS') else NEW_YORK


def local_day(stamp, venue):
    return datetime.fromtimestamp(stamp / 1000, venue.timezone).date()


def at(day, clock, venue):
    return int(datetime.combine(day, clock, venue.timezone).timestamp() * 1000)


def slots(day, venue, start=None, end=None, width=HALF_HOUR):
    for opens, closes in venue.regular:
        left, right = at(day, opens, venue), at(day, closes, venue)
        if start is not None:
            left, right = max(left, start), min(right, end)
        for opening in range(left, right, width):
            yield opening, min(opening + width, right)


def expected_close(venue, now):
    day = local_day(now, venue)
    regular = list(slots(day, venue))
    cutoff = regular[7][1]
    return cutoff if day.weekday() < 5 and cutoff <= now < cutoff + NOTICE_AGE else None


def reply(session, ticker, interval, **period):
    last = None
    for host in HOSTS:
        try:
            response = session.get(f'https://{host}/v8/finance/chart/{quote(ticker, safe="")}',
                                   params={**period, 'interval': interval, 'includePrePost': 'false'},
                                   timeout=(2, 3))
            response.raise_for_status()
            result = response.json()['chart']['result'][0]
            venue = venue_for(ticker)
            meta = result['meta']
            if (meta['symbol'] != ticker or meta['currency'] != venue.currency
                    or meta['exchangeTimezoneName'] != venue.timezone.key):
                raise ValueError('Unexpected native listing')
            return result
        except (requests.RequestException, ValueError, KeyError, TypeError, IndexError) as error:
            last = error
    raise ValueError('Native market quotes unavailable') from last


def quote_rows(payload):
    prices = payload['indicators']['quote'][0]
    times = payload['timestamp']
    columns = [prices[key] for key in ('open', 'high', 'low', 'close', 'volume')]
    if any(len(col) != len(times) for col in columns) or sorted(set(times)) != times:
        raise ValueError('Incomplete or unordered native quotes')
    result = {}
    for stamp, opening, high, low, closing, volume in zip(times, *columns):
        values = (opening, high, low, closing, volume)
        if None not in values and all(map(math.isfinite, values)) and volume >= 0 and 0 < low <= min(opening, closing) <= max(opening, closing) <= high:
            result[stamp * 1000] = Bar(stamp * 1000, *values)
    return result


def sessions(payload, venue):
    meta = payload['meta']
    periods = meta.get('tradingPeriods', [])
    if isinstance(periods, dict):
        periods = periods['regular']
    exchange = {}
    for interval in (value for day in periods for value in day):
        start, end = interval['start'] * 1000, interval['end'] * 1000
        day = local_day(start, venue)
        previous = exchange.get(day, (start, end))
        exchange[day] = min(start, previous[0]), max(end, previous[1])
    if not exchange:
        raise ValueError('Regular market session information unavailable')
    return exchange


def aggregate(rows, timestamp):
    bars = [b for b, _ in rows]
    return (Bar(timestamp, bars[0].open, max(b.high for b in bars), min(b.low for b in bars),
                bars[-1].close, sum(b.volume for b in bars)), rows[-1][1])


def intraday(payload, venue, now):
    raw = quote_rows(payload)
    exchange = sessions(payload, venue)
    # The next advertised open or the published regular-market trade time is
    # evidence against promoting the still-forming last vendor candle.
    published = max(max(payload['timestamp']), payload['meta'].get('regularMarketTime', 0)) * 1000
    as_of = min(now, published)
    lower, complete, parts = [], set(), {}
    for day, (start, end) in sorted(exchange.items()):
        market = list(slots(day, venue, start, end))
        if not market or market[0][0] >= as_of:
            continue
        known = [(op, cl) for op, cl in market if cl <= as_of]
        if any(op not in raw for op, _ in known):
            # Earlier history remains available as daily proof. The 4H
            # scanner must start after the last interval we cannot verify.
            lower, complete, parts = [], set(), {}
            continue
        for i in range(0, len(known), 8):
            chunk = known[i:i+8]
            if len(chunk) < 8 and len(known) < len(market):
                continue
            op = chunk[0][0]
            lower.append(aggregate([(raw[a], b) for a, b in chunk], op))
            parts[op] = [(a, b, raw[a]) for a, b in chunk]
            if len(chunk) == 8 and all(cl-op == HALF_HOUR for op, cl in chunk):
                complete.add(op)
    return lower, complete, parts, exchange


def weekly_history(payload, venue, exchange, now):
    days = []
    for stamp, bar in quote_rows(payload).items():
        day = local_day(stamp, venue)
        if day.weekday() >= 5:
            continue
        session = list(slots(day, venue, *exchange[day])) if day in exchange else list(slots(day, venue))
        if session and session[-1][1] <= now:
            days.append((Bar(session[0][0], bar.open, bar.high, bar.low, bar.close, bar.volume), session[-1][1]))

    def monday(row):
        day = local_day(row[0].timestamp, venue)
        return day - timedelta(days=day.weekday())

    weekly = [aggregate(list(rows), at(week, time(), venue))
              for week, rows in groupby(days, key=monday)
              if at(week + timedelta(days=5), time(), venue) <= now]
    return weekly, days


def more_precise_touch(session, ticker, pieces, zone):
    hit = next(((start, end) for start, end, bar in pieces if bar.volume > 0 and enters(bar, zone)), None)
    if hit is None:
        return None
    start, end = hit
    five = 5 * MINUTE
    raw = quote_rows(reply(session, ticker, '5m', period1=start//1000, period2=end//1000))
    if any(stamp not in raw for stamp in range(start, end, five)):
        raise ValueError('Incomplete native 5m first-contact evidence')
    return next((min(stamp + five, end) for stamp in range(start, end, five)
                 if raw[stamp].volume > 0 and enters(raw[stamp], zone)), None)


def cached(path, key):
    if not path.is_file():
        return None
    data = json.loads(path.read_bytes())
    return data['payload'] if data['key'] == key else None


def preserve(path, key, payload):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps({'key': key, 'payload': payload}, separators=(',', ':')), encoding='utf-8')
    temporary.replace(path)


def cash_weekly(base, cache, now, *, verify=False):
    ticker = ASIAN.get(base, base)
    venue = venue_for(ticker)
    cutoff = expected_close(venue, now)
    if cutoff is None and not verify:
        return {'symbol':ticker, 'status':'waiting_session', 'events':[]}
    path = Path(cache) / 'cash-weekly'
    path.mkdir(parents=True, exist_ok=True)
    daily_file, intraday_file = path/f'{ticker}-daily.json', path/f'{ticker}-30m.json'
    day_key = local_day(now, venue).isoformat()
    with requests.Session() as session:
        session.trust_env = False
        session.headers.update({'User-Agent': 'Mozilla/5.0', 'Accept':'application/json'})
        saved_price = cached(intraday_file, cutoff) if cutoff is not None and not verify else None
        price = saved_price or reply(session, ticker, '30m', range='1mo')
        lower, complete, parts, exchange = intraday(price, venue, now)
        daily = cached(daily_file, day_key) if not verify else None
        if daily is None:
            daily = reply(session, ticker, '1d', range='5y')
            preserve(daily_file, day_key, daily)
        upper, days = weekly_history(daily, venue, exchange, now)
        state = {'symbol':ticker, 'events':[], 'weeks':len(upper), 'four_hour_bars':len(complete)}
        if not upper or not complete:
            return {**state, 'status':'data_unavailable'}
        if cutoff is not None and any(closed == cutoff and b.timestamp in complete for b, closed in lower):
            if not verify and saved_price is None:
                preserve(intraday_file, cutoff, price)
        elif not verify:
            # Early closes and holidays never produce a full 4-hour signal.
            current = exchange.get(local_day(now, venue))
            if current and current[1] < cutoff:
                return {**state, 'status':'waiting_session'}
            return {**state, 'status':'data_unavailable'}
        if len(upper) < 21:
            return {**state, 'status':'warming_up'}
        if verify:
            return {**state, 'status':'verified'}
        events = scan_ob_cisd(
            ticker, upper, lower, '1w', now, source=f'원본 주식·ETF · {venue.currency}',
            unit=venue.currency, digits=2, long_only=venue.currency == 'CNY',
            full_starts=complete, prehistory=days, notice_age=NOTICE_AGE,
            resolve_touch=lambda start, zone: more_precise_touch(session, ticker, parts[start], zone),
        )
        return {**state, 'status':'checked', 'events':events}


def scan_cash_markets(bases, cache, now, *, verify=False):
    def scan(base):
        try:
            return cash_weekly(base, cache, now, verify=verify)
        except (OSError, requests.RequestException, ValueError, KeyError, TypeError, IndexError) as error:
            return {'symbol':ASIAN.get(base, base), 'status':'data_unavailable', 'events':[],
                    'error':type(error).__name__}

    selected = {}
    needs_data = []
    for base in bases:
        if base not in CASH_BASES:
            continue
        ticker = ASIAN.get(base, base)
        if verify or expected_close(venue_for(ticker), now) is not None:
            needs_data.append(base)
        else:
            selected[base] = {'symbol':ticker, 'status':'waiting_session', 'events':[]}
    if not needs_data:
        return selected
    with ThreadPoolExecutor(max_workers=8) as workers:
        selected.update(zip(needs_data, workers.map(scan, needs_data)))
    return selected
