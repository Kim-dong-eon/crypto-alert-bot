"""Closed-candle Telegram observations independent of the 1:5 alert rules."""

from bisect import bisect_left
from dataclasses import dataclass

from src.ict_engine import TF_MS, frame_open
from src.ict_overlap import Registry, kst
from src.ict_swings import ConfirmedSwings


FIVE = TF_MS['5m']
HOUR = TF_MS['1h']
FOUR = TF_MS['4h']
CISD_WINDOW = 2 * HOUR
NOTICE_AGE = 15 * 60_000


@dataclass
class WatchBlock:
    timeframe: str
    direction: int
    low: float
    high: float
    boundary: float
    created: int
    structure: str = ''
    fvg_at: int | None = None


@dataclass
class PullbackWatch:
    block: WatchBlock
    touched_at: int
    confirmed_at: int | None = None
    level: float | None = None
    origin: float | None = None
    volume_ratio: float | None = None


def four_hour_blocks(bars):
    """A strong close through a previously confirmed swing creates the zone."""
    swings = ConfirmedSwings('4h')
    broken = set()
    seen_origins = set()
    blocks = []
    trend = 0
    for index, bar in enumerate(bars):
        previous = bars[index - 2] if index >= 2 else None
        gap = 0 if previous is None else 1 if bar.low > previous.high else -1 if bar.high < previous.low else 0
        closed = bar.timestamp + FOUR
        if blocks and blocks[-1].created == bar.timestamp and blocks[-1].direction == gap:
            blocks[-1].fvg_at = closed
        for direction, pivot in ((1, swings.last_high), (-1, swings.last_low)):
            if pivot is None or (direction, pivot.origin) in broken or direction * (bar.close - pivot.price) <= 0:
                continue
            broken.add((direction, pivot.origin))
            structure = 'CHoCH' if trend == -direction else 'BOS'
            trend = direction
            if index < 20:
                continue
            average_body = sum(abs(b.close - b.open) for b in bars[index - 20:index]) / 20
            if average_body <= 0 or direction * (bar.close - bar.open) < 1.5 * average_body:
                continue
            origin = next((b for b in reversed(bars[max(0, index - 12):index])
                           if direction * (b.close - b.open) < 0), None)
            if origin is None or (direction, origin.timestamp) in seen_origins:
                continue
            seen_origins.add((direction, origin.timestamp))
            low, high = sorted((origin.open, origin.close))
            blocks.append(WatchBlock('4h', direction, low, high, origin.low if direction == 1 else origin.high,
                                     closed, structure, closed if gap == direction else None))
        swings.confirm(bar)
    return blocks


def hourly_blocks(bars):
    registry = Registry(departure_ob_frames=('1h',))
    return [WatchBlock('1h', zone.direction, zone.low, zone.high, zone.stop, zone.created)
            for bar in bars for zone in registry.step('1h', bar) if zone.kind == 'OB' and zone.low < zone.high]


def intersects(bar, block):
    return bar.low <= block.high and bar.high >= block.low


def breaches(bar, direction, boundary):
    return bar.low < boundary if direction == 1 else bar.high > boundary


def available_blocks(frames, replay_start):
    """Use upper candles before the 5m tape to rule out older first visits."""
    blocks = []
    for timeframe, find in (('4h', four_hour_blocks), ('1h', hourly_blocks)):
        bars = frames[timeframe]
        times = [bar.timestamp for bar in bars]
        history_end = bisect_left(times, replay_start)
        for block in find(bars):
            first = bisect_left(times, block.created)
            if any(intersects(bar, block) or breaches(bar, block.direction, block.boundary)
                   for bar in bars[first:history_end]):
                continue
            blocks.append(block)
    return sorted(blocks, key=lambda block: block.created)


def cisd_at(bars, index, direction):
    if index < 20:
        return None
    bar = bars[index]
    if direction * (bar.close - bar.open) <= 0:
        return None
    after = index
    while after and direction * (bars[after - 1].close - bars[after - 1].open) < 0 and bars[after - 1].volume > 0:
        after -= 1
    if after == index:
        return None
    opposite = bars[after:index]
    level = max(direction * price for b in opposite for price in (b.open, b.close))
    if direction * bar.close <= level:
        return None
    average = sum(b.volume for b in bars[index - 20:index]) / 20
    if average <= 0 or bar.volume <= 1.5 * average:
        return None
    origin = min((b.low if direction == 1 else -b.high) for b in (*opposite, bar))
    pullback = direction * (direction * bar.close - .33 * (direction * bar.close - origin))
    return pullback, direction * origin, bar.volume / average


def scan_watch_alerts(symbol, frames, now):
    # Slice independent of the deeper production history so this replay is cheap.
    history = {'5m': 400, '1h': 240, '4h': 240}
    frames = {tf: frames.get(tf, ())[-limit:] for tf, limit in history.items()}
    for tf, bars in frames.items():
        if not bars or bars[-1].timestamp + TF_MS[tf] != frame_open(now, tf):
            return []
        if any(b.timestamp - a.timestamp != TF_MS[tf] for a, b in zip(bars, bars[1:])):
            return []
    lower = frames['5m']
    # Start at a common boundary so no first contact falls in a partly covered
    # higher-timeframe candle. Keep the preceding 5m bars for CISD warm-up.
    start = (lower[0].timestamp + FOUR - 1) // FOUR * FOUR
    first_index = bisect_left([bar.timestamp for bar in lower], start)
    blocks = iter(available_blocks(frames, start))
    upcoming = next(blocks, None)
    waiting = []
    pullbacks = []
    events = []
    for index in range(first_index, len(lower)):
        bar = lower[index]
        closed = bar.timestamp + FIVE
        while upcoming is not None and upcoming.created <= bar.timestamp:
            waiting.append(upcoming)
            upcoming = next(blocks, None)
        if not bar.volume:
            continue
        reasons = {}
        confirmations = {}
        remaining = []
        for watch in pullbacks:
            block = watch.block
            direction = block.direction
            expires = (watch.confirmed_at or watch.touched_at) + CISD_WINDOW
            if closed > expires or breaches(bar, direction, block.boundary):
                continue
            if watch.confirmed_at is None:
                if direction not in confirmations:
                    confirmations[direction] = cisd_at(lower, index, direction)
                confirmation = confirmations[direction]
                if confirmation is not None:
                    watch.level, watch.origin, watch.volume_ratio = confirmation
                    watch.confirmed_at = closed
            elif breaches(bar, direction, watch.origin):
                continue
            elif bar.low <= watch.level <= bar.high:
                reasons['cisd', direction] = {'kind': 'cisd', 'direction': direction,
                                             'price': watch.level, 'ratio': watch.volume_ratio,
                                             'confirmed_at': watch.confirmed_at, 'timeframe': block.timeframe}
                continue
            remaining.append(watch)
        pullbacks = remaining
        untouched = []
        for block in waiting:
            if breaches(bar, block.direction, block.boundary):
                continue
            if not intersects(bar, block):
                untouched.append(block)
                continue
            pullbacks.append(PullbackWatch(block, closed))
            if block.timeframe == '4h':
                reasons['ob', block.direction] = {'kind': 'ob', 'direction': block.direction,
                                                  'low': block.low, 'high': block.high, 'structure': block.structure,
                                                  'fvg': block.fvg_at is not None and block.fvg_at <= closed}
        waiting = untouched
        if reasons and now - closed < NOTICE_AGE:
            events.append({'id': f'{symbol}:{closed}', 'symbol': symbol, 'closed': closed,
                           'reasons': list(reasons.values())})
    return events


def format_watch_alert(event):
    lines = [f"[ICT 관찰 · Bitget {event['symbol']}]", kst(event['closed']) + ' · 5분봉 마감']
    for reason in sorted(event['reasons'], key=lambda r: r['kind'] != 'ob'):
        side = '롱' if reason['direction'] == 1 else '숏'
        if reason['kind'] == 'ob':
            fvg = ' · FVG 동반' if reason['fvg'] else ''
            lines.append(f"{side} · 4H OB 첫 복귀 ({reason['structure']}{fvg}) "
                         f"{reason['low']:.9g}~{reason['high']:.9g}")
        else:
            lines.append(f"{side} · 5m CISD 뒤 첫 33% 눌림 {reason['price']:.9g} · 거래량 {reason['ratio']:.2f}배")
    return '\n'.join(lines)


def deliver_watch_alerts(events, ledger, send, now):
    counts = {'sent': 0, 'failed': 0, 'uncertain': 0}
    if not events:
        return counts
    receipts = ledger.state.setdefault('ict_watch_receipts', {})
    for event in events:
        key = event['id']
        if key in receipts or now - event['closed'] >= NOTICE_AGE:
            continue
        for old_key, value in list(receipts.items()):
            if now - value['closed'] >= NOTICE_AGE:
                del receipts[old_key]
        # Hold ambiguous attempts to avoid duplicates after a transport timeout.
        receipts[key] = {'closed': event['closed'], 'outcome': 'attempted'}
        ledger.save()
        try:
            ok = send(format_watch_alert(event)) is True
        except Exception:
            ok = False
        if ok:
            receipts[key]['outcome'] = 'confirmed'
            counts['sent'] += 1
        elif getattr(getattr(send, '__self__', None), 'last_receipt', {}).get('outcome') == 'rejected':
            del receipts[key]
            counts['failed'] += 1
        else:
            receipts[key]['outcome'] = 'unknown'
            counts['uncertain'] += 1
        ledger.save()
    return counts
