"""Observe a first upper OB return, CISD, and a closed pullback that holds."""

from bisect import bisect_left
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR

from src.ict_engine import Swing, TF_MS
from src.ict_swings import ConfirmedSwings
from src.structure_review import turns

MINUTE = 60_000
NOTICE_AGE = 12 * MINUTE
FOUR_HOUR_ATR = 1.5
FOUR_HOUR_BREAKOUT_VOLUME = 1.2
TRACKS = {'4h': ('5m', 2 * TF_MS['1h']), '1d': ('1h', 48 * TF_MS['1h']),
          '1w': ('4h', TF_MS['1w'])}


def four_hour_turns(rows):
    closes = {bar.timestamp: closed for bar, closed in rows}
    return turns([bar for bar, _ in rows], FOUR_HOUR_ATR, 0, close_times=closes)


def known_swings(rows, tf):
    if tf != '4h':
        swings = ConfirmedSwings(tf)
        for bar, _ in rows:
            yield swings.last_high, swings.last_low
            swings.confirm(bar)
        return
    points = iter(four_hour_turns(rows))
    point = next(points, None)
    latest = {}
    for bar, _ in rows:
        while point is not None and point['confirmed_at'] <= bar.timestamp:
            origin = rows[point['index']][0].timestamp
            latest[point['kind']] = Swing(point['kind'], point['price'], origin, point['confirmed_at'])
            point = next(points, None)
        yield latest.get('high'), latest.get('low')


def upper_zones(rows, tf):
    broken, used = set(), set()
    for i, ((bar, closed), (high, low)) in enumerate(zip(rows, known_swings(rows, tf))):
        for side, swing in ((1, high), (-1, low)):
            if (swing is None or (side, swing.origin) in broken
                    or bar.timestamp - swing.origin >= 240 * TF_MS[tf]
                    or side * (bar.close - swing.price) <= 0):
                continue
            broken.add((side, swing.origin))
            if i < 20 or not bar.volume:
                continue
            typical = sum(abs(b.close - b.open) for b, _ in rows[i-20:i]) / 20
            if typical <= 0 or side * (bar.close - bar.open) < 1.5 * typical:
                continue
            volume_ratio = None
            if tf == '4h':
                average_volume = sum(b.volume for b, _ in rows[i-20:i]) / 20
                if average_volume <= 0 or bar.volume / average_volume < FOUR_HOUR_BREAKOUT_VOLUME:
                    continue
                volume_ratio = bar.volume / average_volume
            origin = next((b for b, _ in reversed(rows[max(0, i-12):i])
                           if side * (b.close - b.open) < 0), None)
            if origin is None or (side, origin.timestamp) in used:
                continue
            used.add((side, origin.timestamp))
            lo, hi = sorted((origin.open, origin.close))
            evidence = {'origin': origin.timestamp, 'breakOpen': bar.timestamp, 'pivot': swing.price,
                        'breakClose': bar.close, 'multiple': abs(bar.close - bar.open) / typical}
            if volume_ratio is not None:
                evidence['breakoutVolume'] = volume_ratio
            yield {'lo': lo, 'hi': hi, 'side': side, 'formed': closed,
                   'boundary': origin.low if side == 1 else origin.high,
                   'formation': evidence}


def cisd_level(rows, i, side):
    """A close against the immediately preceding opposing bodies."""
    bar = rows[i][0]
    if i == 0 or side * (bar.close - bar.open) <= 0:
        return None
    prices = []
    for previous, _ in reversed(rows[:i]):
        if previous.volume <= 0 or side * (previous.close - previous.open) >= 0:
            break
        prices.extend((side * previous.open, side * previous.close))
    if not prices or side * bar.close <= max(prices):
        return None
    earlier = rows[max(0, i-20):i]
    average = sum(b.volume for b, _ in earlier) / len(earlier)
    return side * max(prices), bar.volume / average if average > 0 and i >= 20 else None


def enters(bar, zone):
    return bar.low <= zone['hi'] and bar.high >= zone['lo']


def adverse(bar, side):
    return bar.low if side == 1 else bar.high


def price_plan(entry, boundary, side, increment):
    entry, stop = Decimal(str(entry)), Decimal(str(boundary))
    if increment is not None:
        unit = Decimal(str(increment))
        if not unit.is_finite() or unit <= 0:
            raise ValueError('Invalid instrument price increment')
        if side == 1:
            stop = ((stop / unit).to_integral_value(rounding=ROUND_CEILING) - 1) * unit
        else:
            stop = ((stop / unit).to_integral_value(rounding=ROUND_FLOOR) + 1) * unit
    risk = side * (entry - stop)
    target = entry + 3 * side * risk
    if risk <= 0 or stop <= 0 or target <= 0:
        return None
    return {'entry': float(entry), 'stop': float(stop), 'target': float(target)}


def pullback(rows, start, zone, lower_tf, window, now, increment, first_touch=None, *,
             full_starts=None, notice_age=NOTICE_AGE):
    side, boundary = zone['side'], zone['boundary']
    touch = signal = level = reference = volume = contact_open = None
    pulled = False
    for i in range(start, len(rows)):
        bar, closed = rows[i]
        if bar.volume <= 0:
            continue
        if side * (adverse(bar, side) - boundary) < 0:
            break
        if touch is None:
            if enters(bar, zone):
                touch = closed if first_touch is None else first_touch
                contact_open = bar.timestamp
                if now - touch > 2 * window + notice_age:
                    break
            continue
        complete = (closed - bar.timestamp == TF_MS[lower_tf] if full_starts is None
                    else bar.timestamp in full_starts)
        if not complete:
            continue
        if signal is not None:
            if closed > signal + window or side * (adverse(bar, side) - level) < 0:
                signal = None
                pulled = False
            else:
                pulled |= side * (adverse(bar, side) - reference) < 0
                if pulled and side * (bar.close - reference) >= 0 and side * (bar.close - bar.open) > 0:
                    if now - closed >= notice_age:
                        break
                    plan = price_plan(bar.close, boundary, side, increment)
                    if plan:
                        return {**zone, 'touch': touch, 'contactOpen': contact_open, 'signal': signal,
                                'confirmed': closed, 'cisdLevel': level, 'volume': volume,
                                'pullbackPrice': adverse(bar, side), 'stage': 'ready', 'plan': plan}
                    break
                continue
        if closed > touch + window:
            break
        result = cisd_level(rows, i, side)
        if result:
            level, volume = result
            reference, signal = bar.close, closed
    return None


def price_panel(rows, tf, limit):
    return {'tf': tf, 'stamp': rows[-1][1], 'swings': [],
            'bars': [[b.timestamp, closed, b.open, b.high, b.low, b.close] for b, closed in rows[-limit:]]}


def four_hour_panel(upper, lower, closed, session=None):
    """Build a display-only snapshot from five-minute candles already closed."""
    panel = price_panel(upper, '4h', 42)
    panel['swings'] = [(upper[p['index']][0].timestamp, p['price']) for p in four_hour_turns(upper)]
    if panel['stamp'] == closed:
        return panel
    five = TF_MS['5m']
    if session is None:
        opening = closed // TF_MS['4h'] * TF_MS['4h']
        expected = [(op, op + five) for op in range(opening, closed, five)]
    else:
        expected = next((session[i:i+48] for i in range(0, len(session), 48)
                         if session[i][0] < closed <= session[min(i+47, len(session)-1)][1]), [])
        expected = [(op, end) for op, end in expected if end <= closed]
    if not expected or expected[-1][1] != closed or expected[0][0] < panel['stamp']:
        return panel
    prices = {(bar.timestamp, end): bar for bar, end in lower}
    if any(slot not in prices for slot in expected):
        return panel
    pieces = [prices[slot] for slot in expected]
    panel['partial'] = [pieces[0].timestamp, closed, pieces[0].open,
                        max(bar.high for bar in pieces), min(bar.low for bar in pieces), pieces[-1].close]
    return panel


def scan_ob_cisd(symbol, upper, lower, tf, now, *, source, unit, digits, increment=None,
                 long_only=False, resolve_touch=None, full_starts=None, prehistory=None,
                 notice_age=NOTICE_AGE, history_start=None, chart_session=None):
    """Examine only known candles. Each row carries its actual close time."""
    low_tf, window = TRACKS[tf]
    if not upper or not lower or not 0 <= now - lower[-1][1] < notice_age:
        return []
    times = [b.timestamp for b, _ in lower]
    # A partial upper candle at the start of lower data cannot prove a first visit.
    earlier = upper if prehistory is None else prehistory
    if history_start is None:
        history_start = next((b.timestamp for b, _ in earlier if b.timestamp >= times[0]), None)
    if history_start is None:
        return []
    events = {}
    for zone in upper_zones(upper, tf):
        formed = zone['formed']
        if (long_only and zone['side'] < 0) or now - formed >= 220 * TF_MS[tf]:
            continue
        if any(enters(b, zone) or zone['side'] * (adverse(b, zone['side']) - zone['boundary']) < 0
               for b, _ in earlier if formed <= b.timestamp < history_start):
            continue
        i = bisect_left(times, max(formed, history_start))
        checked = pullback(lower, i, zone, low_tf, window, now, increment,
                           full_starts=full_starts, notice_age=notice_age)
        if not checked:
            continue
        if resolve_touch is not None:
            exact_touch = resolve_touch(checked['contactOpen'], zone)
            if exact_touch is None:
                continue
            checked = pullback(lower, i, zone, low_tf, window, now, increment, exact_touch,
                               full_starts=full_starts, notice_age=notice_age)
            if not checked:
                continue
        closed = checked['confirmed']
        current = events.get(closed)
        if current and current['zone']['formed'] >= formed:
            continue
        upper_chart = [row for row in upper if row[1] <= closed]
        lower_chart = [row for row in lower if row[1] <= closed]
        overview = (four_hour_panel(upper_chart, lower_chart, closed, chart_session)
                    if tf == '4h' else price_panel(upper_chart, tf, 42))
        events[closed] = {'id': f'{source}:{symbol}:{tf}:{closed}', 'symbol': symbol,
                          'source': source, 'unit': unit, 'decimal': digits, 'stamp': closed,
                          'price': checked['plan']['entry'], 'zone': checked, 'expires': closed + notice_age,
                          'charts': [overview, price_panel(lower_chart, low_tf, 30)]}
    return list(events.values())


def scan_perp(instrument, frames, now, *, tf='4h', resolve_touch=None):
    lower_tf, _ = TRACKS[tf]
    upper, lower = ([(b, b.timestamp + TF_MS[tf]) for b in frames.get(tf, ()) if b.timestamp + TF_MS[tf] <= now]
                    for tf in (tf, lower_tf))
    if not upper or not lower or any(b[0].timestamp - a[0].timestamp != TF_MS[tf]
                                    for tf, rows in ((tf, upper), (lower_tf, lower)) for a, b in zip(rows, rows[1:])):
        return []
    unit = instrument.get('priceMultiplier')
    tick = Decimal(str(unit)) if unit else None
    if tick is None or not tick.is_finite() or tick <= 0:
        return []
    digits = max(0, -tick.normalize().as_tuple().exponent)
    return scan_ob_cisd(instrument['symbol'] + '.P', upper[-240:], lower[-400:], tf, now,
                        source='Bitget 무기한 선물', unit='USDT', digits=digits, increment=tick,
                        resolve_touch=resolve_touch)
