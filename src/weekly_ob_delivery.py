"""Weekly OB observations on the normal Bitget scan and Telegram photo route."""

from pathlib import Path

from config.overlap_settings import CRYPTO_BASES, DIVERSIFIER_BASES
from src.ict_engine import TF_MS, closed_bars, frame_open
from src.ob_cisd_alerts import NOTICE_AGE, enters, scan_perp

BASES = frozenset((*CRYPTO_BASES, *DIVERSIFIER_BASES))
FOUR = TF_MS['4h']
FIVE = TF_MS['5m']
RECEIPTS = 'weekly_ob_cisd_receipts'


def first_touch(market, symbol, cached, start, zone):
    end = start + FOUR
    bars = [b for b in cached if start <= b.timestamp < end]
    if [b.timestamp for b in bars] != list(range(start, end, FIVE)):
        payload = market.get('history-candles', category='USDT-FUTURES', symbol=symbol,
                             interval='5m', endTime=str(end), limit='50')['data']
        rows = sorted((int(r[0]), *map(float, r[1:6])) for r in payload if start <= int(r[0]) < end)
        bars = closed_bars(rows, '5m', end)
    if [b.timestamp for b in bars] != list(range(start, end, FIVE)):
        raise ValueError('Incomplete 5m history for the first weekly OB contact')
    return next((b.timestamp + FIVE for b in bars if b.volume > 0 and enters(b, zone)), None)


def weekly_status(instrument, frames, now):
    if instrument.get('baseCoin') not in BASES:
        return 'outside_scope'
    if now - frame_open(now, '4h') >= NOTICE_AGE:
        return 'waiting_close'
    for tf in ('1w', '4h'):
        if not frames.get(tf) or frames[tf][-1].timestamp + TF_MS[tf] != frame_open(now, tf):
            return 'data_unavailable'
    return 'checked'


def weekly_events(market, instrument, frames, now):
    if weekly_status(instrument, frames, now) != 'checked':
        return []
    symbol = instrument['symbol']
    cached = frames.get('5m', ())
    return scan_perp(instrument, frames, now, tf='1w',
                     resolve_touch=lambda start, zone: first_touch(market, symbol, cached, start, zone))


def deliver_weekly(events, ledger, send_images, now, folder, *, preview=False):
    """Record an attempt before upload so a timeout cannot cause a duplicate."""
    counts = {'sent': 0, 'failed': 0, 'uncertain': 0, 'previewed': 0}
    if not events or (send_images is None and not preview):
        return counts
    from src.watchlist_photo import render_watch_photo, watch_caption

    receipts = ledger.state.get(RECEIPTS, {})
    for event in events:
        key = event['id']
        expiry = event.get('expires', event['stamp'] + NOTICE_AGE)
        if not event['stamp'] <= now < expiry or (send_images is not None and key in receipts):
            continue
        symbol = event['symbol'].removesuffix('.P')
        file = Path(folder) / f'{symbol}_weekly_ob_{event["stamp"]}.png'
        try:
            path = render_watch_photo(event, file, preview=send_images is None)
        except (OSError, TypeError, ValueError) as error:
            print(f'{symbol} 주봉 차트 생성 실패 ({type(error).__name__})', flush=True)
            counts['failed'] += 1
            continue
        if send_images is None:
            counts['previewed'] += 1
            continue

        receipts = {k: r for k, r in receipts.items() if now < r.get('expires', r['stamp'] + NOTICE_AGE)}
        receipts[key] = {'stamp': event['stamp'], 'expires': expiry, 'outcome': 'attempted'}
        ledger.state[RECEIPTS] = receipts
        ledger.save()
        try:
            sent = send_images([(path, watch_caption(event))]) is True
        except Exception:
            sent = False
        receipt = getattr(getattr(send_images, '__self__', None), 'last_receipt', {})
        if sent:
            receipts[key]['outcome'] = 'confirmed'
            counts['sent'] += 1
        elif receipt.get('outcome') == 'rejected':
            del receipts[key]
            counts['failed'] += 1
        else:
            receipts[key]['outcome'] = 'unknown'
            counts['uncertain'] += 1
        ledger.save()
    return counts
