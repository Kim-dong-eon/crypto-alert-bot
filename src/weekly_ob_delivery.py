"""Closed-bar OB checks on Bitget and Telegram photo delivery."""

from pathlib import Path

from config.overlap_settings import CRYPTO_BASES, DIVERSIFIER_BASES
from src.ict_engine import TF_MS, closed_bars, frame_open
from src.ob_cisd_alerts import NOTICE_AGE, TRACKS, enters, scan_perp

BASES = frozenset((*CRYPTO_BASES, *DIVERSIFIER_BASES))
FOUR = TF_MS['4h']
FIVE = TF_MS['5m']
RECEIPTS = 'weekly_ob_cisd_receipts'
PHOTO_TRACKS = {'1w': (RECEIPTS, 'weekly_ob'), '4h': ('four_hour_ob_cisd_receipts', 'four_hour_ob'),
                '1d': ('daily_ob_cisd_receipts', 'daily_ob')}


def first_touch(market, symbol, cached, start, zone, *, duration=FOUR):
    end = start + duration
    bars = [b for b in cached if start <= b.timestamp < end]
    if [b.timestamp for b in bars] != list(range(start, end, FIVE)):
        payload = market.get('history-candles', category='USDT-FUTURES', symbol=symbol,
                             interval='5m', endTime=str(end), limit='50')['data']
        rows = sorted((int(r[0]), *map(float, r[1:6])) for r in payload if start <= int(r[0]) < end)
        bars = closed_bars(rows, '5m', end)
    if [b.timestamp for b in bars] != list(range(start, end, FIVE)):
        raise ValueError('Incomplete 5m history for the first OB contact')
    return next((b.timestamp + FIVE for b in bars if b.volume > 0 and enters(b, zone)), None)


def ob_status(instrument, frames, now, tf):
    if instrument.get('baseCoin') not in BASES:
        return 'outside_scope'
    lower, _ = TRACKS[tf]
    if now - frame_open(now, lower) >= NOTICE_AGE:
        return 'waiting_close'
    for frame in (tf, lower):
        if not frames.get(frame) or frames[frame][-1].timestamp + TF_MS[frame] != frame_open(now, frame):
            return 'data_unavailable'
    return 'checked'


def weekly_events(market, instrument, frames, now):
    if ob_status(instrument, frames, now, '1w') != 'checked':
        return []
    symbol = instrument['symbol']
    cached = frames.get('5m', ())
    return scan_perp(instrument, frames, now, tf='1w',
                     resolve_touch=lambda start, zone: first_touch(market, symbol, cached, start, zone))


def deliver_ob_photos(events, ledger, send_images, now, folder, *, tf='1w', preview=False):
    """Record an attempt before upload so a timeout cannot cause a duplicate."""
    counts = {'sent': 0, 'failed': 0, 'uncertain': 0, 'previewed': 0}
    if not events or (send_images is None and not preview):
        return counts
    from src.watchlist_photo import render_watch_photo, watch_caption

    receipt_key, filename_tag = PHOTO_TRACKS[tf]
    receipts = ledger.state.get(receipt_key, {})
    for event in events:
        key = event['id']
        expiry = event.get('expires', event['stamp'] + NOTICE_AGE)
        if not event['stamp'] <= now < expiry or (send_images is not None and key in receipts):
            continue
        symbol = event['symbol'].removesuffix('.P')
        file = Path(folder) / f'{symbol}_{filename_tag}_{event["stamp"]}.png'
        try:
            path = render_watch_photo(event, file, preview=send_images is None)
        except (OSError, TypeError, ValueError) as error:
            print(f'{symbol} {tf} OB 차트 생성 실패 ({type(error).__name__})', flush=True)
            counts['failed'] += 1
            continue
        if send_images is None:
            counts['previewed'] += 1
            continue

        receipts = {k: r for k, r in receipts.items() if now < r.get('expires', r['stamp'] + NOTICE_AGE)}
        receipts[key] = {'stamp': event['stamp'], 'expires': expiry, 'outcome': 'attempted'}
        ledger.state[receipt_key] = receipts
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
