"""Summarize which configured markets the Actions run actually scanned."""

import json
import os
from pathlib import Path
import sys

from config.overlap_settings import BASES
from src.weekly_ob_delivery import BASES as WEEKLY_BASES


WEEKLY_LABELS = {'checked': '마감 확인 완료', 'waiting_close': '다음 4시간봉 마감 대기',
                 'waiting_session': '정규장 4시간봉 마감 대기', 'warming_up': '주봉 이력 누적 중',
                 'data_unavailable': '시세 확인 보류', 'outside_scope': '대상 아님'}


def coverage(report):
    instruments = {item['baseCoin']: item['symbol'] for item in report.get('instruments', [])}
    results = {item['symbol']: item for item in report.get('symbols', [])}
    failures = {item['symbol'] for item in report.get('failures', [])}
    cash = report.get('cash_weekly', {})
    missing, incomplete, rows = [], [], []
    scanned = weekly_selected = weekly_checked = weekly_waiting = weekly_cash = 0
    for base in BASES:
        symbol = instruments.get(base)
        result = results.get(symbol)
        is_weekly = base in WEEKLY_BASES
        if is_weekly and symbol:
            weekly_selected += 1
        if not symbol:
            status = '거래소 조건 미충족'
            missing.append(base)
        elif result is None:
            status = '검사 보류'
            incomplete.append(base)
        else:
            scanned += 1
            tracks = result.get('tracks', {}).values()
            if symbol in failures or any(track.get('status') == 'data_unavailable' for track in tracks):
                status = '일부 시세 확인 보류'
                incomplete.append(base)
            else:
                status = '검사 완료'
        if base in cash:
            weekly_selected += 1
            weekly_cash += 1
            weekly = cash[base]['status']
            weekly_symbol = cash[base]['symbol']
        else:
            weekly = (result or {}).get('weekly_ob_status') if is_weekly else 'outside_scope'
            weekly_symbol = f'{symbol}.P' if is_weekly and symbol else '—'
        weekly_checked += weekly == 'checked'
        weekly_waiting += weekly in ('waiting_close', 'waiting_session')
        detail = WEEKLY_LABELS.get(weekly, '검사 기록 없음')
        rows.append((base, symbol or '—', status, f'{weekly_symbol} · {detail}'))
    outputs = {'configured': len(BASES), 'selected': len(instruments), 'scanned': scanned,
               'incomplete': len(incomplete), 'missing': ', '.join(missing) or '없음',
               'incomplete_symbols': ', '.join(incomplete) or '없음',
               'weekly_selected': weekly_selected, 'weekly_cash': weekly_cash,
               'weekly_checked': weekly_checked, 'weekly_waiting': weekly_waiting}
    summary = ['## 종목별 알림 검사', '',
               f"등록 {len(BASES)} · 대상 선정 {len(instruments)} · 검사 도달 {scanned} · 일부 보류 {len(incomplete)}",
               f"주봉→4시간봉 대상 {weekly_selected} · 원본 주식·ETF {weekly_cash} · 이번 마감 검사 {weekly_checked} · 다음 마감 대기 {weekly_waiting}",
               '', '| 등록 종목 | Bitget 계약 | 기존 알림 검사 | 주봉→4시간봉 |', '|---|---|---|---|']
    summary.extend('| ' + ' | '.join(row) + ' |' for row in rows)
    return outputs, '\n'.join(summary) + '\n'


def main():
    snapshot = Path(sys.argv[1])
    if snapshot.is_file():
        outputs, summary = coverage(json.loads(snapshot.read_bytes()))
    else:
        outputs = {key: '—' for key in ('configured', 'selected', 'scanned', 'incomplete', 'missing',
                                        'incomplete_symbols', 'weekly_selected', 'weekly_cash', 'weekly_checked', 'weekly_waiting')}
        summary = '이번 실행에서 검사 결과 파일이 생성되지 않았습니다.\n'
    with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as handle:
        handle.writelines(f'{key}={value}\n' for key, value in outputs.items())
    with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as handle:
        handle.write(summary)


if __name__ == '__main__':
    main()
