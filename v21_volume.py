"""Volume-reference charts and the verified USDT venue comparison."""
from urllib.parse import urlencode


# 24 completed hourly bars ending 2026-12-18 12:00 UTC. Values are quote turnover
# from Binance klines, OKX volCcyQuote and Bitget market candles, rounded to USDT.
SNAPSHOT = "2026-12-18 21:00 KST"
VENUES = ("BINANCE", "OKX", "BITGET")
FUTURES_TURNOVER = {
    "BTC": (13_438_043_392, 7_929_136_704, 2_965_791_280),
    "ZEC": (864_711_065, 714_319_321, 50_639_292),
    "XAU": (1_939_159_889, 274_486_978, 291_017_280),
    "XPT": (15_804_089, 747_507, 1_012_360),
    "QQQ": (452_017_530, 46_932_514, 46_491_755),
    "MU": (1_495_494_323, 362_942_215, 151_060_696),
    "LLY": (4_448_153, 511_306, 199_328),
    "NVDA": (2_004_406_513, 592_321_483, 137_325_615),
    "AAPL": (67_669_282, 9_070_101, 6_585_728),
    "BE": (35_162_980, 2_742_944, 3_503_635),
    "MINIMAX": (93_860_653, 23_330_843, 6_377_805),
    "ZHIPU": (87_025_629, 24_593_639, 12_141_291),
    "ZHONGJI": (32_365_674, 23_639_285, 3_152_343),
    "KUAISHOU": (1_147_514, 547_176, 92_199),
    "ASML": (6_706_735, 544_837, 278_199),
    "MEDIATEK": (105_772, None, 612_495),
}
SPOT_TURNOVER = {
    "BTC": (1_241_113_045, 472_545_836, 292_498_856),
    "ZEC": (69_144_476, 28_168_280, 3_484_587),
}

EQUITY_SPOT = {
    "QQQ": "NASDAQ:QQQ", "MU": "NASDAQ:MU", "LLY": "NYSE:LLY",
    "NVDA": "NASDAQ:NVDA", "AAPL": "NASDAQ:AAPL", "BE": "NYSE:BE",
    "MINIMAX": "HKEX:100", "ZHIPU": "HKEX:2513", "ZHONGJI": "HKEX:3308",
    "KUAISHOU": "HKEX:1024", "ASML": "EURONEXT:ASML", "MEDIATEK": "TWSE:2454",
}
METAL_SPOT = {"XAU": "OANDA:XAUUSD", "XPT": "ICE:XPTUSD"}


def volume_leader(turnover):
    observed = ((venue, value) for venue, value in zip(VENUES, turnover) if value is not None)
    return max(observed, key=lambda row: row[1])[0]


def futures_chart(symbol):
    return f"{volume_leader(FUTURES_TURNOVER[symbol])}:{symbol}USDT.P"


def spot_reference(symbol):
    if symbol in SPOT_TURNOVER:
        venue = volume_leader(SPOT_TURNOVER[symbol])
        return "현물 거래대금 1위", f"{venue}:{symbol}USDT"
    if symbol in METAL_SPOT:
        return "현물 가격 참고 (장외 거래량 집계 없음)", METAL_SPOT[symbol]
    return "현물 거래량 · 원시장", EQUITY_SPOT[symbol]


def tradingview(symbol, minutes):
    params = urlencode({"symbol": symbol, "interval": minutes})
    return f"https://www.tradingview.com/chart/?{params}"


def volume_footer(symbol, minutes):
    futures = futures_chart(symbol)
    spot_label, spot = spot_reference(symbol)
    return (f"선물 거래대금 1위 · {futures}\n"
            f"{tradingview(futures, minutes)}\n"
            f"{spot_label} · {spot}\n"
            f"{tradingview(spot, minutes)}\n"
            f"1위 집계 · {SNAPSHOT}까지 24시간\n"
            "Binance / OKX / Bitget USDT 거래대금")
