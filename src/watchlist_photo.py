"""Render a market snapshot as one phone-sized photo and a short caption."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.patches import Rectangle
from matplotlib.ticker import FuncFormatter, MaxNLocator

from src.overlap_charts import configure_font
from src.ob_cisd_alerts import FOUR_HOUR_BREAKOUT_VOLUME


KST = timezone(timedelta(hours=9))
TF = {'1w': '주봉', '4h': '4시간봉', '5m': '5분봉', '1d': '일봉', '1h': '1시간봉'}
STATUS = {'near': '첫 접촉 대기', 'seen': '첫 접촉 기록', 'pending': 'CISD 대기',
          'confirmed': 'CISD 확인', 'ready': '눌림 마감 확인'}
BG, PANEL, GRID = '#111923', '#172330', '#2a3949'
WHITE, MUTED, BLUE, CYAN, GOLD = '#f1f5f9', '#b6c4d3', '#a8c4ff', '#82e3f5', '#f5d383'
UP, DOWN = '#36c8a7', '#f37d90'


def stamp(value, full=True):
    return datetime.fromtimestamp(value / 1000, KST).strftime('%m/%d %H:%M' if full else '%m/%d')


def price(market, value):
    return f"{value:,.{market['decimal']}f}"


def zone_text(market, zone):
    return f"{price(market, zone['lo'])}–{price(market, zone['hi'])}"


def next_check(zone, lower):
    if zone is None:
        return '다음 상위봉 구간 확정 대기'
    if zone['stage'] == 'near':
        return f"첫 접촉 뒤 {TF[lower]} 마감 확인"
    if zone['stage'] == 'seen':
        return f"{stamp(zone['touch'])} 접촉 · {TF[lower]} 반응 확인"
    if zone['stage'] == 'pending':
        return f"{stamp(zone['touch'])} 접촉 · 5분봉 CISD 대기"
    return f"{stamp(zone['signal'])} CISD 마감 · 거래량 {zone['volume']:.2f}배"


def watch_caption(market):
    """Plain text for the Telegram photo caption, below the chart."""
    upper, lower = (chart['tf'] for chart in market['charts'])
    zone = market['zone']
    if zone is None:
        return f"{TF[upper]}에서 첫 접촉을 볼 유효한 오더블록이 없었습니다."
    evidence = zone['formation']
    level = price(market, evidence['pivot'])
    broken = f"고점 {level} 돌파" if zone['side'] == 1 else f"저점 {level} 이탈"
    reason = f"{TF[upper]} 종가가 {broken} · 직전 반대색 봉 몸통이 OB 구간"
    if zone['stage'] == 'ready':
        edge = price(market, zone['cisdLevel'])
        side, reaction = ('롱·매수', '위에서 눌림을 지킴') if zone['side'] == 1 else ('숏·매도', '아래에서 반등이 막힘')
        plan = zone['plan']
        volume = evidence.get('breakoutVolume')
        volume_line = (f"4시간봉 돌파 거래량 {volume:.2f}배 · 기준 {FOUR_HOUR_BREAKOUT_VOLUME:.2f}배\n"
                       if volume is not None else '')
        return (f"[{TF[upper]}→{TF[lower]}] {market['symbol']} · {side} 진입 검토\n"
                f"진입 참고 {price(market, plan['entry'])} · 손절 {price(market, plan['stop'])} · "
                f"참고가 기준 3R {price(market, plan['target'])} {market['unit']}\n"
                f"{volume_line}OB 첫 복귀 → CISD → {edge} {reaction} · {stamp(zone['confirmed'])} KST 마감")
    if zone['stage'] == 'confirmed':
        return f"{reason}\n첫 접촉 뒤 {TF[lower]} CISD 마감 · 거래량은 직전 20봉 평균의 {zone['volume']:.2f}배"
    return f"{reason}\n{next_check(zone, lower)}"


def draw_chart(ax, panel, market, overview):
    partial = panel.get('partial') if overview else None
    bars = [*panel['bars'], partial] if partial else panel['bars']
    zone = market['zone']
    closes = [bar[1] for bar in bars]
    openings = {bar[0]: index for index, bar in enumerate(bars)}
    count = len(bars)
    ax.set_facecolor(PANEL)
    ax.set_axisbelow(True)
    ax.grid(axis='y', color=GRID, linewidth=.65)
    for spine in ax.spines.values():
        spine.set_color(GRID)
    ax.tick_params(axis='both', color=GRID, labelcolor=MUTED, labelsize=10, length=2)
    ax.yaxis.tick_right()
    ax.yaxis.set_major_locator(MaxNLocator(nbins=4))
    ax.yaxis.set_major_formatter(FuncFormatter(lambda value, _: price(market, value)))
    ticks = [0, count // 2, count - 1] if overview else [0, count - 1]
    ax.set_xticks(ticks, [stamp(closes[index], not overview or (partial and index == count-1))
                          for index in ticks])

    low = min(row[4] for row in bars)
    high = max(row[3] for row in bars)
    spread = max(high - low, high * .002)
    have_zone = zone and zone['formed'] <= panel['stamp']
    if have_zone and zone['lo'] <= high + spread * .35 and zone['hi'] >= low - spread * .35:
        start = next((i + .48 for i, end in enumerate(closes) if end >= zone['formed']), 0)
        if zone['formed'] <= bars[0][0]:
            start = -.5
        ax.add_patch(Rectangle((start, zone['lo']), count + .48 - start, zone['hi'] - zone['lo'],
                               facecolor='#739dff33', edgecolor=BLUE, linewidth=.85, zorder=2))
        low, high = min(low, zone['lo']), max(high, zone['hi'])
    elif have_zone:
        above = zone['lo'] > high
        ax.text(.025, .94 if above else .08, '▲ 관찰 구간은 위쪽' if above else '▼ 관찰 구간은 아래쪽',
                transform=ax.transAxes, color=BLUE, fontsize=10, va='top' if above else 'bottom',
                bbox={'facecolor': PANEL, 'edgecolor': 'none', 'pad': 2}, zorder=7)

    ax.set_xlim(-.8, count + .48)
    ax.set_ylim(low - spread * .12, high + spread * .17)
    if zone and zone.get('plan'):
        options = (('stop', DOWN), ('target', UP)) if overview else (('entry', GOLD),)
        for key, ink in options:
            value = zone['plan'][key]
            if ax.get_ylim()[0] <= value <= ax.get_ylim()[1]:
                ax.axhline(value, color=ink, linewidth=.85, linestyle=(0, (4, 4)), alpha=.8)
        if not overview:
            ax.axhline(zone['cisdLevel'], color=CYAN, linewidth=.85, linestyle=(0, (4, 4)), alpha=.8)
    for index, (_, _, op, hi, lo, cl) in enumerate(bars):
        ink = UP if cl >= op else DOWN
        height = max(abs(op - cl), spread * .003)
        if partial and index == count-1:
            ax.axvspan(index-.48,index+.48,color=GOLD,alpha=.10,zorder=1)
            ax.vlines(index,lo,hi,color=GOLD,linewidth=1.2,linestyles='--',zorder=4)
            ax.add_patch(Rectangle((index-.29,min(op,cl)),.58,height,facecolor='none',
                                   edgecolor=GOLD,linewidth=1.2,linestyle='--',zorder=5))
            continue
        ax.vlines(index, lo, hi, color=ink, linewidth=.8, zorder=3)
        ax.add_patch(Rectangle((index - .29, min(op, cl)), .58, height,
                               facecolor=ink, edgecolor='none', zorder=4))
    swings = [(openings[t], value) for t, value in panel['swings'] if t in openings]
    if len(swings) > 1:
        ax.plot(*zip(*swings), color=CYAN, linewidth=1.25, marker='o', markersize=2.4, alpha=.84, zorder=5)

    def mark(index, label, ink, level=0):
        if index is None:
            return
        ax.axvline(index, color=ink, linewidth=.8, linestyle=(0, (3, 4)), alpha=.78, zorder=6)
        x = max(1.6, min(count - 3.5, index))
        ax.text(x, .96 - .14 * level, label, color=ink, fontsize=10, ha='center', va='top',
                transform=ax.get_xaxis_transform(), zorder=7,
                bbox={'facecolor': PANEL, 'edgecolor': 'none', 'pad': 1.5})

    if zone and overview:
        evidence = zone['formation']
        origin, broke = openings.get(evidence['origin']), openings.get(evidence['breakOpen'])
        mark(origin, 'OB 봉', GOLD)
        mark(broke, '구간 확정', BLUE, int(origin is not None and broke is not None and abs(broke - origin) < count * .19))
        if panel['tf'] == '4h' and ax.get_ylim()[0] <= evidence['pivot'] <= ax.get_ylim()[1]:
            ax.axhline(evidence['pivot'], color=BLUE, linewidth=.8, linestyle=':', alpha=.75)
            label = '판정 고점' if zone['side'] == 1 else '판정 저점'
            ax.text(.014,evidence['pivot'],f"{label} {price(market, evidence['pivot'])}",
                    transform=ax.get_yaxis_transform(),color=BLUE,fontsize=8.2,va='bottom',
                    bbox={'facecolor':PANEL,'edgecolor':'none','pad':1},zorder=6)
    if have_zone and not overview:
        marks = [(zone['touch'], '첫 접촉', GOLD), (zone['signal'], 'CISD', CYAN)]
        if zone.get('confirmed'):
            marks.append((zone['confirmed'], '눌림 확인', GOLD))
        for level, (moment, label, ink) in enumerate(marks):
            if moment is not None:
                at = next((i for i, row in enumerate(bars) if row[0] < moment <= row[1]), None)
                mark(at, label, ink, level)
                if label == '첫 접촉' and at is not None:
                    bar = bars[at]
                    touched = bar[5] if zone['lo'] <= bar[5] <= zone['hi'] else bar[3 if zone['side']==-1 else 4]
                    ax.scatter(at,touched,s=33,facecolor=GOLD,edgecolor=BG,linewidth=.75,zorder=9)
        if zone.get('plan') and zone['confirmed'] in closes:
            index = closes.index(zone['confirmed'])
            reference = zone['plan']['entry']
            ax.scatter(index, reference, s=53, facecolor=GOLD, edgecolor=BG, linewidth=1, zorder=9)
            ax.annotate('진입 참고', (index, reference), xytext=(-16, -20), textcoords='offset points',
                        color=GOLD, fontsize=10, fontweight='bold', ha='right', va='center',
                        arrowprops={'arrowstyle': '-', 'color': GOLD, 'linewidth': .8},
                        bbox={'facecolor': PANEL, 'edgecolor': 'none', 'pad': 1.5}, zorder=10)


def render_watch_photo(market, path, *, preview=False):
    """Write one PNG. The market snapshot contains closed OHLC and zone evidence."""
    configure_font()
    zone = market['zone']
    upper, lower = market['charts']
    fig = Figure(figsize=(7.4, 9.45), dpi=155, facecolor=BG)
    FigureCanvasAgg(fig)

    def text(x, y, value, size, color=WHITE, **kwargs):
        fig.text(x, y, value, fontsize=size, color=color, va='center', **kwargs)

    def box(x, y, width, height, fill):
        fig.add_artist(Rectangle((x, y), width, height, facecolor=fill, edgecolor='none',
                                 transform=fig.transFigure, zorder=-1))

    status = STATUS[zone['stage']] if zone else '조건 대기'
    plan = zone.get('plan') if zone else None
    text(.05, .961, market['source'] + (' · 저장 시세 예시' if preview else ''), 11, MUTED)
    text(.95, .961, stamp(market['stamp']) + ' KST', 11, MUTED, ha='right')
    text(.05, .916, market['symbol'], 30, fontweight='bold')
    box(.05, .79, .90, .086, PANEL)
    if plan:
        action, ink = ('롱 · 매수', UP) if zone['side'] == 1 else ('숏 · 매도', DOWN)
        text(.95, .915, action, 21, ink, ha='right', fontweight='bold')
        box(.05, .79, .004, .086, GOLD)
        text(.073, .853, '진입 참고가 · 확인봉 종가', 11, GOLD)
        text(.073, .817, f"{price(market, plan['entry'])} {market['unit']}", 22, fontweight='bold')
        text(.925, .852, 'OB 관찰 구간', 11, BLUE, ha='right')
        text(.925, .817, zone_text(market, zone), 12, ha='right')
    else:
        text(.95, .915, price(market, market['price']) + ' ' + market['unit'], 19, ha='right', fontweight='bold')
        box(.05, .79, .003, .086, BLUE)
        side = ('롱' if zone['side'] == 1 else '숏') + ' 관찰 구간' if zone else '관찰 구간'
        text(.073, .853, side, 11, BLUE)
        text(.925, .853, status, 13, GOLD, ha='right', fontweight='bold')
        if zone and zone['stage'] == 'near':
            text(.925, .817, f"경계까지 {zone['distance']:.2f}%", 10, MUTED, ha='right')
        text(.073, .818, f"{zone_text(market, zone)} {market['unit']}" if zone else '대기 중인 구간 없음',
             21, fontweight='bold')

    text(.05, .755, f"전체 흐름 · {TF[upper['tf']]}", 16, fontweight='bold')
    if upper.get('partial'):
        text(.95, .755, f"마감 {stamp(upper['stamp'])} · 진행 {stamp(upper['partial'][1])}",
             9.2, GOLD, ha='right')
    else:
        text(.95, .755, '마감 ' + stamp(upper['stamp']), 10, MUTED, ha='right')
    if upper.get('swings'):
        text(.062,.738,'하늘색 · 1.5 ATR 확정 파동',8.3,CYAN)
    draw_chart(fig.add_axes([.058, .492, .803, .238]), upper, market, True)

    text(.05, .433, f"확대 · {TF[lower['tf']]}", 16, fontweight='bold')
    text(.05, .408, '마감 ' + stamp(lower['stamp']), 10, MUTED)
    if zone and zone['formed'] > lower['stamp']:
        text(.05, .389, '이 차트의 마지막 봉 이후 구간 확정', 9, GOLD)
    draw_chart(fig.add_axes([.058, .157, .455, .221]), lower, market, False)

    box(.645, .151, .305, .287, PANEL)
    text(.67, .407, '구간 선택 근거', 13, fontweight='bold')
    if zone:
        evidence = zone['formation']
        text(.67, .366, '넘긴 고점' if zone['side'] == 1 else '이탈한 저점', 10, MUTED)
        text(.67, .337, price(market, evidence['pivot']), 16, fontweight='bold')
        text(.67, .294, '돌파봉 마감가', 10, MUTED)
        text(.67, .265, price(market, evidence['breakClose']), 16, fontweight='bold')
        volume = evidence.get('breakoutVolume')
        label, multiple = ('돌파봉 거래량', volume) if volume is not None else ('돌파봉 몸통 크기', evidence['multiple'])
        text(.67, .222, label, 10, MUTED)
        text(.67, .195, f"20봉 평균의 {multiple:.2f}배", 11, BLUE)
    else:
        text(.67, .339, '확정 고점·저점 돌파 후\n오더블록 구간을\n다시 관찰합니다.', 11, MUTED, linespacing=1.55)

    if plan:
        box(.05, .030, .90, .078, PANEL)
        for x, key, name, ink in ((.07, 'entry', '진입 참고가', GOLD), (.37, 'stop', '구조 손절가', DOWN),
                                  (.67, 'target', '참고가 기준 3R', UP)):
            text(x, .086, name, 10, ink)
            text(x, .054, price(market, plan[key]), 16, fontweight='bold')
    else:
        box(.05, .036, .90, .064, PANEL)
        text(.07, .068, '확인 결과' if zone and zone['stage'] == 'confirmed' else '다음 확인', 11, BLUE)
        text(.245, .068, next_check(zone, lower['tf']), 13, GOLD, fontweight='bold')
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, facecolor=BG)
    return path
