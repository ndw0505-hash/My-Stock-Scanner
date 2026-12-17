#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
동원님 매매 판독기 자동 수집 & 채점 엔진 (로컬 PC / GitHub Actions 공용)
- 1. 차트 판독기: yfinance 일봉 -> 50/200일 이격도, RSI(14) 계산 + Finviz 시장 이평선 상회비율 시도
- 2. 적정주가 판독기: Koyfin 5년 P/E 밴드(분기 1회 config) + 주가 연동 현재 P/E + Yahoo Finance PEG + 목표주가 상승여력
- 3. 역발상 판독기: VIX(yfinance) + HY Spread(FRED 공식 CSV) + AAII/CBOE/FINRA 자동 수집 시도(실패 시 config 백업값 유지)
- 결과: history.json 누적 저장 + data.js 갱신 (index.html에서 즉시 시각화)
"""

import os
import re
import io
import json
import math
import datetime
import requests
import pandas as pd
import yfinance as yf

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")
HISTORY_PATH = os.path.join(BASE_DIR, "history.json")
DATA_JS_PATH = os.path.join(BASE_DIR, "data.js")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
}


# ==========================================================
# 엑셀 1~5점 판독 수식 (원본 엑셀과 100% 동일)
# ==========================================================
def score_market_sma(pct):
    if pct >= 80: return 5
    if pct >= 70: return 4
    if pct >= 30: return 3
    if pct >= 20: return 2
    return 1


def score_sma50(pct):
    if pct >= 15: return 5
    if pct >= 10: return 4
    if pct >= 0: return 3
    if pct >= -10: return 2
    return 1


def score_sma200(pct):
    if pct >= 15: return 5
    if pct >= 10: return 4
    if pct >= -10: return 3
    if pct >= -15: return 2
    return 1


def score_rsi(rsi):
    if rsi >= 70: return 5
    if rsi >= 60: return 4
    if rsi >= 30: return 3
    if rsi >= 21: return 2
    return 1


def score_market_pe(mpe):
    if mpe >= 19: return 5
    if mpe >= 18: return 4
    if mpe >= 16: return 3
    if mpe >= 15: return 2
    return 1


def score_pe_band(cur_pe, low, avg):
    if avg == low:
        return 3
    pos = (cur_pe - low) / (avg - low)
    if pos >= 1.0: return 5
    if pos >= 0.8: return 4
    if pos >= 0.6: return 3
    if pos >= 0.4: return 2
    return 1


def score_peg(peg):
    if peg >= 2.5: return 5
    if peg >= 2.0: return 4
    if peg >= 1.5: return 3
    if peg >= 1.0: return 2
    return 1


def score_upside(upside_ratio):
    if upside_ratio >= 0.20: return 1
    if upside_ratio >= 0.10: return 2
    if upside_ratio >= 0.05: return 3
    if upside_ratio >= 0.00: return 4
    return 5


def score_bull_bear(spread):
    if spread >= 30: return 5
    if spread >= 20: return 4
    if spread >= -20: return 3
    if spread >= -30: return 2
    return 1


def score_put_call(pc):
    if pc < 0.4: return 5
    if pc < 0.5: return 4
    if pc < 1.0: return 3
    if pc < 1.2: return 2
    return 1


def score_vix(vix):
    if vix < 15: return 5
    if vix < 20: return 4
    if vix < 30: return 3
    if vix < 40: return 2
    return 1


def score_margin_debt(yoy_pct):
    if yoy_pct >= 40: return 5
    if yoy_pct >= 20: return 4
    if yoy_pct >= -20: return 3
    if yoy_pct >= -30: return 2
    return 1


def score_hy_spread(hy, hy_1y_low, hy_prev=None):
    if hy <= 3.0:
        return 5
    if hy <= min(4.0, hy_1y_low + 1.0):
        return 4
    if hy <= 5.0:
        return 3
    # 5% 초과 시 상승세(2) vs 정점 후 하락(-1%)(1)
    if hy_prev is not None and (hy_prev - hy) >= 1.0:
        return 1
    return 2


# ==========================================================
# 기술적 지표 계산 (RSI 14 - Wilder's Smoothing)
# ==========================================================
def compute_rsi(close_series, period=14):
    delta = close_series.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, float("nan"))
    rsi = 100 - (100 / (1 + rs))
    val = rsi.iloc[-1]
    return round(float(val), 2) if pd.notna(val) else 50.0


# ==========================================================
# 외부 시장/역발상 데이터 수집기 (안전한 Fallback 내장)
# ==========================================================
def fetch_fred_hy_spread(fallback_val, fallback_low):
    url = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=BAMLH0A0HYM2"
    try:
        res = requests.get(url, headers=HEADERS, timeout=15)
        res.raise_for_status()
        df = pd.read_csv(io.StringIO(res.text))
        col = df.columns[1]
        df[col] = pd.to_numeric(df[col], errors="coerce")
        df = df.dropna(subset=[col])
        recent = df.tail(252)[col]
        latest = round(float(recent.iloc[-1]), 2)
        low_1y = round(float(recent.min()), 2)
        high_3m = round(float(df.tail(63)[col].max()), 2)
        return latest, low_1y, high_3m, "자동(FRED)"
    except Exception as e:
        print(f"  [참고] FRED HY Spread 조회 실패 -> 백업값 사용 ({e})")
        return fallback_val, fallback_low, None, "수동/유지"


def fetch_vix(fallback_val):
    try:
        hist = yf.Ticker("^VIX").history(period="10d")
        if not hist.empty:
            val = round(float(hist["Close"].dropna().iloc[-1]), 2)
            return val, "자동(Yahoo)"
    except Exception as e:
        print(f"  [참고] VIX 조회 실패 -> 백업값 사용 ({e})")
    return fallback_val, "수동/유지"


def fetch_finviz_market_breadth(fb_200, fb_50):
    """Finviz 메인 페이지에서 시장 SMA50 / SMA200 상회 비율(%) 파싱 시도"""
    try:
        res = requests.get("https://finviz.com/", headers=HEADERS, timeout=15)
        if res.status_code == 200:
            text = res.text
            # Finviz 메인 HTML에 SMA50 / SMA200 Above % 텍스트가 포함되는 경우 추출
            m50 = re.search(r"SMA50.*?Above\s*([0-9]+(?:\.[0-9]+)?)%", text, re.S | re.I)
            m200 = re.search(r"SMA200.*?Above\s*([0-9]+(?:\.[0-9]+)?)%", text, re.S | re.I)
            if m50 and m200:
                return round(float(m200.group(1)), 1), round(float(m50.group(1)), 1), "자동(Finviz)"
    except Exception as e:
        print(f"  [참고] Finviz 시장 비율 조회 실패 -> 백업값 사용 ({e})")
    return fb_200, fb_50, "수동/유지"


def fetch_aaii_spread(fallback_val):
    """AAII Sentiment Survey 공개 페이지에서 이번 주 Bull-Bear Spread 추출 (3중 검증)"""
    import html
    try:
        res = requests.get("https://www.aaii.com/sentimentsurvey", headers=HEADERS, timeout=15)
        if res.status_code == 200:
            text = re.sub(r"<script[^>]*>.*?</script>", " ", res.text, flags=re.S | re.I)
            text = re.sub(r"<style[^>]*>.*?</style>", " ", text, flags=re.S | re.I)
            text = html.unescape(re.sub(r"<[^>]+>", " ", text))
            text = text.replace("\u2212", "-").replace("\u2013", "-").replace("\u2014", "-")
            text = re.sub(r"\s+", " ", text)

            # 1순위: 화면에 표시된 'Bull-Bear Spread: -1.0 pp' 직접 추출
            m_spread = re.search(
                r"Bull\s*-\s*Bear\s*Spread\s*[:\s]*([+-]?\s*[0-9]+(?:\.[0-9]+)?)\s*(?:pp|%)",
                text,
                re.I,
            )
            if m_spread:
                val = round(float(m_spread.group(1).replace(" ", "")), 1)
                if -80.0 <= val <= 80.0:
                    return val, "자동(AAII)"

            # 2순위: Bullish + Neutral + Bearish 합계가 100% 근처인 이번 주 수치 검증
            m_tri = re.search(
                r"Bullish\s+([0-9]{1,2}\.[0-9])%.*?Neutral\s+([0-9]{1,2}\.[0-9])%.*?Bearish\s+([0-9]{1,2}\.[0-9])%",
                text,
                re.I,
            )
            if m_tri:
                b, n, br = float(m_tri.group(1)), float(m_tri.group(2)), float(m_tri.group(3))
                if 98.0 <= (b + n + br) <= 102.0:
                    return round(b - br, 1), "자동(AAII)"

            # 3순위: Recent weekly results 첫 줄 (MM/DD/YYYY Bull% Neu% Bear%)
            m_row = re.search(
                r"\b\d{1,2}/\d{1,2}/20\d{2}\s+([0-9]{1,2}\.[0-9])%\s+([0-9]{1,2}\.[0-9])%\s+([0-9]{1,2}\.[0-9])%",
                text,
            )
            if m_row:
                b, n, br = float(m_row.group(1)), float(m_row.group(2)), float(m_row.group(3))
                if 98.0 <= (b + n + br) <= 102.0:
                    return round(b - br, 1), "자동(AAII)"
    except Exception as e:
        print(f"  [참고] AAII 조회 실패 -> 백업값 사용 ({e})")
    return fallback_val, "수동/유지"


def fetch_cboe_put_call(fallback_val):
    """CBOE 일간 Equity Put/Call Ratio 조회 시도"""
    try:
        res = requests.get("https://www.cboe.com/us/options/market_statistics/daily/", headers=HEADERS, timeout=15)
        if res.status_code == 200:
            m = re.search(r"EQUITY\s+PUT/CALL\s+RATIO[^0-9]{0,120}([0-9]\.[0-9]{2})", res.text, re.I)
            if m:
                return round(float(m.group(1)), 2), "자동(CBOE)"
    except Exception as e:
        print(f"  [참고] CBOE Put/Call 조회 실패 -> 백업값 사용 ({e})")
    return fallback_val, "수동/유지"


def fetch_yahoo_peg(ticker_obj, fallback_peg, is_etf):
    if is_etf:
        return fallback_peg, "ETF고정"
    try:
        info = ticker_obj.info or {}
        for key in ("trailingPegRatio", "pegRatio"):
            val = info.get(key)
            if val is not None and isinstance(val, (int, float)) and val > 0 and not math.isnan(val):
                return round(float(val), 2), "자동(Yahoo)"
    except Exception:
        pass
    return fallback_peg, "수동/유지"


# ==========================================================
# 메인 실행 로직
# ==========================================================
def run_update():
    print("==============================================")
    print("  동원님 매매 판독기 자동 수집 시작")
    print("==============================================")

    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        config = json.load(f)

    if os.path.exists(HISTORY_PATH):
        with open(HISTORY_PATH, "r", encoding="utf-8") as f:
            history = json.load(f)
    else:
        history = {"config_meta": config.get("meta", {}), "snapshots": []}

    mkt_cfg = config["market_baseline"]
    con_cfg = config["contrarian_manual_fallback"]
    stocks = config["stocks"]

    # 1) 모든 종목 + SPY 일봉 한 번에 다운로드 (최근 1년치 -> SMA200, SMA50, RSI14 충분)
    fetch_tickers = list({s.get("fetch_ticker", s["ticker"]) for s in stocks} | {"SPY"})
    print(f"[1/4] {len(fetch_tickers)}개 종목 주가·차트 데이터 수집 중...")
    raw_df = yf.download(fetch_tickers, period="15mo", interval="1d", group_by="ticker", auto_adjust=True, progress=False)

    def get_close_series(tkr):
        try:
            if len(fetch_tickers) == 1:
                s = raw_df["Close"].dropna()
            else:
                s = raw_df[tkr]["Close"].dropna()
            return s
        except Exception:
            return pd.Series(dtype=float)

    # 2) 시장 지표 계산 (SPY 연동 시장 P/E + Finviz 시장 이평선 상회 비율)
    print("[2/4] 시장 지표 및 역발상 판독기 수집 중...")
    spy_series = get_close_series("SPY")
    if not spy_series.empty:
        spy_cur = float(spy_series.iloc[-1])
        market_pe = round(mkt_cfg["market_pe_base"] * (spy_cur / mkt_cfg["spy_base_price"]), 2)
        market_pe_source = "자동(SPY연동)"
    else:
        market_pe = mkt_cfg["market_pe_base"]
        market_pe_source = "수동/유지"

    market_pe_score = score_market_pe(market_pe)

    sma200_pct, sma50_pct, breadth_source = fetch_finviz_market_breadth(
        mkt_cfg["manual_market_sma200_pct"], mkt_cfg["manual_market_sma50_pct"]
    )
    mkt_sma200_score = score_market_sma(sma200_pct)
    mkt_sma50_score = score_market_sma(sma50_pct)

    # 3) 역발상 판독기 5대 지표 수집
    vix_val, vix_src = fetch_vix(con_cfg["vix"])
    hy_val, hy_low, hy_high3m, hy_src = fetch_fred_hy_spread(con_cfg["hy_spread"], con_cfg["hy_spread_1y_low"])
    bb_val, bb_src = fetch_aaii_spread(con_cfg["bull_bear_spread"])
    pc_val, pc_src = fetch_cboe_put_call(con_cfg["put_call_ratio"])
    md_val, md_src = con_cfg["margin_debt_yoy"], "수동/월간"

    ovr = con_cfg.get("manual_scores_override", {})
    if ovr.get("enabled"):
        s_bb = ovr["bull_bear"]
        s_pc = ovr["put_call"]
        s_vix = ovr["vix"]
        s_md = ovr["margin_debt"]
        s_hy = ovr["hy_spread"]
    else:
        s_bb = score_bull_bear(bb_val)
        s_pc = score_put_call(pc_val)
        s_vix = score_vix(vix_val)
        s_md = score_margin_debt(md_val)
        s_hy = score_hy_spread(hy_val, hy_low, hy_high3m)

    contrarian_total = round((s_bb + s_pc + s_vix + s_md + s_hy) / 5.0, 2)

    # 4) 개별 종목 20개 채점
    print("[3/4] 개별 종목 차트·적정주가·종합 점수 채점 중...")
    items = []
    for s in stocks:
        tkr = s["ticker"]
        ftkr = s.get("fetch_ticker", tkr)
        closes = get_close_series(ftkr)

        if len(closes) >= 200:
            cur_price = round(float(closes.iloc[-1]), 2)
            sma50 = float(closes.tail(50).mean())
            sma200 = float(closes.tail(200).mean())
            sma50_disp = round(((cur_price / sma50) - 1) * 100, 2)
            sma200_disp = round(((cur_price / sma200) - 1) * 100, 2)
            rsi_val = compute_rsi(closes, 14)
        elif not closes.empty:
            cur_price = round(float(closes.iloc[-1]), 2)
            sma50 = float(closes.tail(min(50, len(closes))).mean())
            sma200 = float(closes.mean())
            sma50_disp = round(((cur_price / sma50) - 1) * 100, 2)
            sma200_disp = round(((cur_price / sma200) - 1) * 100, 2)
            rsi_val = compute_rsi(closes, 14)
        else:
            cur_price = s["base_price"]
            sma50_disp = 0.0
            sma200_disp = 0.0
            rsi_val = 50.0

        # Koyfin 기준 P/E에 주가 변동률 연동 (매일 현재 P/E 자동 추적)
        cur_pe = round(s["base_pe"] * (cur_price / s["base_price"]), 2) if s["base_price"] else s["base_pe"]

        # Yahoo Finance PEG 조회
        yf_obj = yf.Ticker(ftkr)
        peg_val, peg_src = fetch_yahoo_peg(yf_obj, s["fallback_peg"], s["is_etf"])

        # 차트 판독 점수 (엑셀 원본과 동일하게 4항목 평균: 시장200 + 시장50 + 종목200 + RSI)
        sc_sma50 = score_sma50(sma50_disp)
        sc_sma200 = score_sma200(sma200_disp)
        sc_rsi = score_rsi(rsi_val)
        sc_chart = round((mkt_sma200_score + mkt_sma50_score + sc_sma200 + sc_rsi) / 4.0, 2)

        # 적정주가 판독 점수
        sc_pe = score_pe_band(cur_pe, s["pe_band_low"], s["pe_band_avg"])
        sc_peg = score_peg(peg_val)
        if s["is_etf"] or s["target_price"] is None:
            upside_pct = None
            sc_up = s.get("etf_fixed_upside_score") or 3
        else:
            upside_ratio = (s["target_price"] - cur_price) / cur_price
            upside_pct = round(upside_ratio * 100, 1)
            sc_up = score_upside(upside_ratio)

        sc_val = round((market_pe_score + sc_pe + sc_peg + sc_up) / 4.0, 2)
        sc_total = round((sc_chart + sc_val + contrarian_total) / 3.0, 2)

        items.append({
            "ticker": tkr,
            "fetch_ticker": ftkr,
            "name": s["name"],
            "sector": s["sector"],
            "holding": s["holding"],
            "is_etf": s["is_etf"],
            "price": cur_price,
            "sma50_disp": sma50_disp,
            "sma200_disp": sma200_disp,
            "rsi": rsi_val,
            "pe_low": s["pe_band_low"],
            "pe_avg": s["pe_band_avg"],
            "cur_pe": cur_pe,
            "peg": peg_val,
            "peg_source": peg_src,
            "target_price": s["target_price"],
            "upside_pct": upside_pct,
            "scores": {
                "sma50": sc_sma50,
                "sma200": sc_sma200,
                "rsi": sc_rsi,
                "chart": sc_chart,
                "pe_band": sc_pe,
                "peg": sc_peg,
                "upside": sc_up,
                "valuation": sc_val,
                "contrarian": contrarian_total,
                "total": sc_total
            },
            "note": s.get("note", "")
        })

    # KST 기준 오늘 날짜로 스냅샷 기록
    kst_now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9)))
    today_str = kst_now.strftime("%Y-%m-%d")
    updated_str = kst_now.strftime("%Y-%m-%d %H:%M KST")

    new_snapshot = {
        "date": today_str,
        "updated_at": updated_str,
        "market": {
            "market_pe": market_pe,
            "market_pe_score": market_pe_score,
            "market_pe_source": market_pe_source,
            "sma200_pct": sma200_pct,
            "sma200_score": mkt_sma200_score,
            "sma200_source": breadth_source,
            "sma50_pct": sma50_pct,
            "sma50_score": mkt_sma50_score,
            "sma50_source": breadth_source
        },
        "contrarian": {
            "bull_bear": {"value": bb_val, "score": s_bb, "source": bb_src},
            "put_call": {"value": pc_val, "score": s_pc, "source": pc_src},
            "vix": {"value": vix_val, "score": s_vix, "source": vix_src},
            "margin_debt": {"value": md_val, "score": s_md, "source": md_src},
            "hy_spread": {"value": hy_val, "score": s_hy, "source": hy_src},
            "total": contrarian_total
        },
        "items": items
    }

    # 동일 날짜 스냅샷이 있으면 교체, 없으면 추가
    snapshots = [snap for snap in history.get("snapshots", []) if snap.get("date") != today_str]
    snapshots.append(new_snapshot)
    snapshots.sort(key=lambda x: x["date"])
    history["config_meta"] = config.get("meta", {})
    history["snapshots"] = snapshots

    print("[4/4] history.json 및 data.js 저장 중...")
    with open(HISTORY_PATH, "w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, indent=2)

    with open(DATA_JS_PATH, "w", encoding="utf-8") as f:
        f.write("window.SCANNER_HISTORY = " + json.dumps(history, ensure_ascii=False, indent=2) + ";\n")
        f.write("window.SCANNER_CONFIG = " + json.dumps(config, ensure_ascii=False, indent=2) + ";\n")

    print(f"완료! 기준일: {updated_str} | 누적 일수: {len(snapshots)}일 | 역발상 점수: {contrarian_total}")


if __name__ == "__main__":
    run_update()
