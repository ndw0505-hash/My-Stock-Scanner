#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
동원님 매매 판독기 자동 수집 & 채점 엔진 v5 (로컬 PC / GitHub Actions 공용)
- 시장 비중 구조: 기존 유지 (차트·적정주가·역발상 1/3씩, 차트 내 시장이평 2개, 적정주가 내 시장 P/E 1개)
- P/E 밴드 상한 완화: 5년 저점 ~ (5년 평균 × 1.2)
- 종목 성격별 4그룹 맞춤 판독:
    * growth (성장·빅테크 9종목): 기존 3대 판독기 + 목표주가 적정배수 PER 60배 캡 적용
    * dividend (배당·리츠 3종목): PEG·성장 목표가 제외 -> 시장 P/E + P/E 밴드(평균×1.2) + 5년 평균 대비 현재 배당률 (3항목)
    * etf (지수 ETF 2종목): 차트 RSI 30 이하 공포 완화 + 적정주가는 시장 P/E + ETF P/E 밴드(평균×1.2) (2항목)
    * crypto (코인주 MSTR): 적자 목표가·P/E·PEG 제외 -> 시장 P/E + mNAV 기준 (2항목)
- 역발상 판독기: AAII(3중) · CBOE Put/Call · VIX · FINRA Margin Debt(3중) · FRED HY Spread(4중)
"""

import os
import re
import io
import html
import json
import math
import zipfile
import datetime
import xml.etree.ElementTree as ET
import requests
import pandas as pd
import yfinance as yf

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")
HISTORY_PATH = os.path.join(BASE_DIR, "history.json")
DATA_JS_PATH = os.path.join(BASE_DIR, "data.js")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

MONTH_MAP = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}


# ==========================================================
# 1~5점 판독 수식 (v5: P/E 상한 평균×1.2 + 종목 성격별 기준)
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


def score_rsi_etf(rsi):
    # 지수 ETF(QQQ·SPY) 전용: RSI 30 이하 공포(1), 30~40 불안(2), 40~60 중립(3), 60~70 과열(4), 70~ 광기(5)
    if rsi >= 70: return 5
    if rsi >= 60: return 4
    if rsi > 40: return 3
    if rsi > 30: return 2
    return 1


def score_market_pe(mpe):
    # 시장 P/E 기준: 22~(5 광기), 21~22(4 과열), 19~21(3 중립), 18~19(2 불안), ~18(1 공포)
    if mpe >= 22: return 5
    if mpe >= 21: return 4
    if mpe >= 19: return 3
    if mpe >= 18: return 2
    return 1


def score_pe_band(cur_pe, low, avg, upper_mult=1.2):
    # P/E 밴드 상한 = 5년 평균 × 1.2 (평균 부근이 중립 3점, 평균×1.2 이상이 광기 5점)
    upper = avg * upper_mult
    if upper <= low:
        return 3
    pos = (cur_pe - low) / (upper - low)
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


def score_dividend_yield(cur_yield, avg_5y_yield):
    # 배당·리츠 전용: 배당률이 5년 평균보다 높을수록 저평가(1점 공포·매수), 낮을수록 고평가(5점 광기·매도)
    if not avg_5y_yield or avg_5y_yield <= 0:
        return 3
    ratio = cur_yield / avg_5y_yield
    if ratio >= 1.20: return 1
    if ratio >= 1.08: return 2
    if ratio >= 0.92: return 3
    if ratio >= 0.80: return 4
    return 5


def score_mnav(mnav):
    # 코인주(MSTR) 전용 mNAV 기준: 3.0~ 광기(5), 2.2~3.0 과열(4), 1.5~2.2 중립(3), 1.1~1.5 불안(2), ~1.1 공포(1)
    if mnav >= 3.0: return 5
    if mnav >= 2.2: return 4
    if mnav >= 1.5: return 3
    if mnav >= 1.1: return 2
    return 1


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
# 날짜 파서 유틸 (FINRA 엑셀 시리얼 / Oct-26 / 2026-10 모두 지원)
# ==========================================================
def normalize_year_month(raw_val):
    s = str(raw_val or "").strip()
    if not s:
        return None
    m = re.match(r"^(\d{4})[-/](\d{1,2})(?:[-/]\d{1,2})?$", s)
    if m:
        y, mo = int(m.group(1)), int(m.group(2))
        if 1990 <= y <= 2100 and 1 <= mo <= 12:
            return f"{y:04d}-{mo:02d}"
    m = re.match(r"^([A-Za-z]{3,9})[-\s]+(?:\d{1,2},?\s+)?(\d{2,4})$", s)
    if m:
        mon_key = m.group(1)[:3].lower()
        if mon_key in MONTH_MAP:
            y = int(m.group(2))
            if y < 100:
                y = 2000 + y if y <= 70 else 1900 + y
            return f"{y:04d}-{MONTH_MAP[mon_key]:02d}"
    m = re.match(r"^(\d{2,4})[-\s]+([A-Za-z]{3,9})$", s)
    if m:
        mon_key = m.group(2)[:3].lower()
        if mon_key in MONTH_MAP:
            y = int(m.group(1))
            if y < 100:
                y = 2000 + y if y <= 70 else 1900 + y
            return f"{y:04d}-{MONTH_MAP[mon_key]:02d}"
    try:
        num = float(s)
        if 30000 <= num <= 70000:
            dt = datetime.date(1899, 12, 30) + datetime.timedelta(days=int(num))
            return f"{dt.year:04d}-{dt.month:02d}"
    except ValueError:
        pass
    return None


def parse_finra_xlsx_bytes(raw_bytes):
    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
        shared_strings = []
        if "xl/sharedStrings.xml" in zf.namelist():
            root_ss = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in root_ss.iter():
                if si.tag.endswith("}si") or si.tag == "si":
                    txt = "".join(t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t")
                    shared_strings.append(txt)

        sheet_files = sorted(
            n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")
        )
        root_sh = ET.fromstring(zf.read(sheet_files[0]))

        records = {}
        for row in root_sh.iter():
            if not (row.tag.endswith("}row") or row.tag == "row"):
                continue
            vals = {}
            for c in row:
                if not (c.tag.endswith("}c") or c.tag == "c"):
                    continue
                ref = c.attrib.get("r", "")
                col_letters = "".join(ch for ch in ref if ch.isalpha())
                t = c.attrib.get("t", "")
                v_el = next((el for el in c if el.tag.endswith("}v") or el.tag == "v"), None)
                if v_el is None or v_el.text is None:
                    if t == "inlineStr":
                        val = "".join(el.text or "" for el in c.iter() if el.tag.endswith("}t") or el.tag == "t")
                    else:
                        continue
                elif t == "s":
                    val = shared_strings[int(v_el.text)]
                else:
                    val = v_el.text
                vals[col_letters] = val

            ym = normalize_year_month(vals.get("A", ""))
            debit_raw = str(vals.get("B", "")).replace(",", "").replace("$", "").strip()
            if ym:
                try:
                    debit_val = float(debit_raw)
                    if debit_val > 0:
                        records[ym] = debit_val
                except ValueError:
                    pass

        if records:
            latest_ym = max(records.keys())
            y, m = map(int, latest_ym.split("-"))
            prev_ym = f"{y - 1:04d}-{m:02d}"
            if prev_ym in records and records[prev_ym] > 0:
                yoy = round(((records[latest_ym] / records[prev_ym]) - 1.0) * 100.0, 2)
                return yoy, latest_ym
    return None


def parse_finra_html_table(raw_html):
    records = {}
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", raw_html, flags=re.S | re.I):
        cells = re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, flags=re.S | re.I)
        if len(cells) >= 2:
            c0 = html.unescape(re.sub(r"<[^>]+>", "", cells[0])).strip()
            c1 = html.unescape(re.sub(r"<[^>]+>", "", cells[1])).replace(",", "").replace("$", "").strip()
            ym = normalize_year_month(c0)
            if ym:
                try:
                    val = float(c1)
                    if val > 0:
                        records[ym] = val
                except ValueError:
                    pass
    if records:
        latest_ym = max(records.keys())
        y, m = map(int, latest_ym.split("-"))
        prev_ym = f"{y - 1:04d}-{m:02d}"
        if prev_ym in records and records[prev_ym] > 0:
            yoy = round(((records[latest_ym] / records[prev_ym]) - 1.0) * 100.0, 2)
            return yoy, latest_ym
    return None


# ==========================================================
# 외부 시장/역발상/종목 데이터 수집기
# ==========================================================
def fetch_fred_hy_spread(fallback_val, fallback_low):
    try:
        db_url = "https://api.dbnomics.world/v22/series/FRED/BAMLH0A0HYM2?observations=1"
        res = requests.get(db_url, headers=HEADERS, timeout=20)
        res.raise_for_status()
        payload = res.json()
        docs = payload.get("series", {}).get("docs", [])
        if docs:
            vals = [float(v) for v in docs[0].get("value", []) if isinstance(v, (int, float)) and not math.isnan(v)]
            if vals:
                recent = vals[-252:]
                latest = round(recent[-1], 2)
                low_1y = round(min(recent), 2)
                high_3m = round(max(vals[-63:]), 2)
                return latest, low_1y, high_3m, "자동(FRED)"
    except Exception as e:
        print(f"  [HY 1순위 DBnomics 실패] {e}")

    start_date = (datetime.date.today() - datetime.timedelta(days=450)).strftime("%Y-%m-%d")
    csv_url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id=BAMLH0A0HYM2&cosd={start_date}"
    try:
        res = requests.get(csv_url, headers=HEADERS, timeout=30)
        res.raise_for_status()
        if "BAMLH0A0HYM2" in res.text:
            df = pd.read_csv(io.StringIO(res.text))
            col = df.columns[1]
            df[col] = pd.to_numeric(df[col], errors="coerce")
            df = df.dropna(subset=[col])
            if not df.empty:
                recent = df.tail(252)[col]
                latest = round(float(recent.iloc[-1]), 2)
                low_1y = round(float(recent.min()), 2)
                high_3m = round(float(df.tail(63)[col].max()), 2)
                return latest, low_1y, high_3m, "자동(FRED)"
    except Exception as e:
        print(f"  [HY 2순위 FRED CSV 실패] {e}")

    try:
        res = requests.get("https://fred.stlouisfed.org/series/BAMLH0A0HYM2", headers=HEADERS, timeout=25)
        res.raise_for_status()
        m = re.search(r"series-meta-observation-value[^>]*>\s*([0-9]+(?:\.[0-9]+)?)", res.text, re.I)
        if not m:
            plain = html.unescape(re.sub(r"<[^>]+>", " ", res.text))
            m = re.search(r"\b20\d{2}-\d{2}-\d{2}\s*:\s*([0-9]+(?:\.[0-9]+)?)", plain)
        if m:
            return round(float(m.group(1)), 2), fallback_low, None, "자동(FRED)"
    except Exception as e:
        print(f"  [HY 3순위 FRED HTML 실패] {e}")

    try:
        res = requests.get("https://ycharts.com/indicators/us_high_yield_master_ii_option_adjusted_spread", headers=HEADERS, timeout=20)
        if res.status_code == 200:
            plain = html.unescape(re.sub(r"<[^>]+>", " ", res.text))
            m = re.search(r"current level of\s+([0-9]+(?:\.[0-9]+)?)%", plain, re.I)
            if m:
                return round(float(m.group(1)), 2), fallback_low, None, "자동(YCharts)"
    except Exception as e:
        print(f"  [HY 4순위 YCharts 실패] {e}")

    return fallback_val, fallback_low, None, "수동/유지"


def fetch_finra_margin_debt(fallback_val):
    discovered_xlsx_url = None
    finra_page = "https://www.finra.org/rules-guidance/key-topics/margin-accounts/margin-statistics"
    try:
        res = requests.get(finra_page, headers=HEADERS, timeout=25)
        if res.status_code == 200:
            m_link = re.search(r'href="([^"]*margin-statistics[^"]*\.xlsx)"', res.text, re.I)
            if m_link:
                href = m_link.group(1)
                discovered_xlsx_url = href if href.startswith("http") else "https://www.finra.org" + href
            parsed = parse_finra_html_table(res.text)
            if parsed:
                yoy, ym = parsed
                return yoy, f"자동(FINRA {ym[2:]})"
    except Exception as e:
        print(f"  [Margin 1순위 FINRA HTML 실패] {e}")

    xlsx_candidates = []
    if discovered_xlsx_url:
        xlsx_candidates.append(discovered_xlsx_url)
    xlsx_candidates.append("https://www.finra.org/sites/default/files/2021-03/margin-statistics.xlsx")

    for url in dict.fromkeys(xlsx_candidates):
        try:
            res = requests.get(url, headers=HEADERS, timeout=25)
            res.raise_for_status()
            parsed = parse_finra_xlsx_bytes(res.content)
            if parsed:
                yoy, ym = parsed
                return yoy, f"자동(FINRA {ym[2:]})"
        except Exception as e:
            print(f"  [Margin 2순위 FINRA XLSX 실패 ({url})] {e}")

    try:
        res = requests.get("https://ycharts.com/indicators/finra_margin_debt", headers=HEADERS, timeout=20)
        if res.status_code == 200:
            plain = html.unescape(re.sub(r"<[^>]+>", " ", res.text))
            m = re.search(r"and\s+([+-]?[0-9]+(?:\.[0-9]+)?)%\s+from one year ago", plain, re.I)
            if m:
                return round(float(m.group(1)), 2), "자동(YCharts)"
    except Exception as e:
        print(f"  [Margin 3순위 YCharts 실패] {e}")

    return fallback_val, "수동/월간"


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
    try:
        res = requests.get("https://finviz.com/", headers=HEADERS, timeout=15)
        if res.status_code == 200:
            text = res.text
            m50 = re.search(r"SMA50.*?Above\s*([0-9]+(?:\.[0-9]+)?)%", text, re.S | re.I)
            m200 = re.search(r"SMA200.*?Above\s*([0-9]+(?:\.[0-9]+)?)%", text, re.S | re.I)
            if m50 and m200:
                return round(float(m200.group(1)), 1), round(float(m50.group(1)), 1), "자동(Finviz)"
    except Exception as e:
        print(f"  [참고] Finviz 시장 비율 조회 실패 -> 백업값 사용 ({e})")
    return fb_200, fb_50, "수동/유지"


def fetch_aaii_spread(fallback_val):
    try:
        res = requests.get("https://www.aaii.com/sentimentsurvey", headers=HEADERS, timeout=15)
        if res.status_code == 200:
            text = re.sub(r"<script[^>]*>.*?</script>", " ", res.text, flags=re.S | re.I)
            text = re.sub(r"<style[^>]*>.*?</style>", " ", text, flags=re.S | re.I)
            text = html.unescape(re.sub(r"<[^>]+>", " ", text))
            text = text.replace("\u2212", "-").replace("\u2013", "-").replace("\u2014", "-")
            text = re.sub(r"\s+", " ", text)

            m_spread = re.search(
                r"Bull\s*-\s*Bear\s*Spread\s*[:\s]*([+-]?\s*[0-9]+(?:\.[0-9]+)?)\s*(?:pp|%)",
                text,
                re.I,
            )
            if m_spread:
                val = round(float(m_spread.group(1).replace(" ", "")), 1)
                if -80.0 <= val <= 80.0:
                    return val, "자동(AAII)"

            m_tri = re.search(
                r"Bullish\s+([0-9]{1,2}\.[0-9])%.*?Neutral\s+([0-9]{1,2}\.[0-9])%.*?Bearish\s+([0-9]{1,2}\.[0-9])%",
                text,
                re.I,
            )
            if m_tri:
                b, n, br = float(m_tri.group(1)), float(m_tri.group(2)), float(m_tri.group(3))
                if 98.0 <= (b + n + br) <= 102.0:
                    return round(b - br, 1), "자동(AAII)"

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
    try:
        res = requests.get("https://www.cboe.com/us/options/market_statistics/daily/", headers=HEADERS, timeout=15)
        if res.status_code == 200:
            m = re.search(r"EQUITY\s+PUT/CALL\s+RATIO[^0-9]{0,120}([0-9]\.[0-9]{2})", res.text, re.I)
            if m:
                return round(float(m.group(1)), 2), "자동(CBOE)"
    except Exception as e:
        print(f"  [참고] CBOE Put/Call 조회 실패 -> 백업값 사용 ({e})")
    return fallback_val, "수동/유지"


def fetch_yahoo_peg(info, fallback_peg):
    try:
        for key in ("trailingPegRatio", "pegRatio"):
            val = info.get(key)
            if val is not None and isinstance(val, (int, float)) and val > 0 and not math.isnan(val):
                return round(float(val), 2), "자동(Yahoo)"
    except Exception:
        pass
    return fallback_peg, "수동/유지"


def fetch_dividend_metrics(ticker_obj, info, cur_price, fallback_yield, fallback_5y_avg):
    """배당·리츠 종목의 현재 배당수익률(%)과 5년 평균 배당수익률(%) 조회"""
    cur_yield = None
    src = "수동/유지"

    # 1순위: 최근 365일 실제 지급 배당금 합계 / 현재가 (단위 혼동 0%)
    try:
        divs = ticker_obj.dividends
        if divs is not None and len(divs) > 0 and cur_price > 0:
            cutoff = pd.Timestamp.now(tz=divs.index.tz) - pd.Timedelta(days=366)
            last_yr = divs[divs.index >= cutoff]
            if len(last_yr) > 0:
                annual_div = float(last_yr.sum())
                y_pct = round((annual_div / cur_price) * 100.0, 2)
                if 0.2 <= y_pct <= 25.0:
                    cur_yield = y_pct
                    src = "자동(Yahoo)"
    except Exception:
        pass

    # 2순위: Yahoo info dividendRate / 현재가
    if cur_yield is None and cur_price > 0:
        try:
            rate = info.get("dividendRate")
            if rate is not None and isinstance(rate, (int, float)) and rate > 0 and not math.isnan(rate):
                y_pct = round((float(rate) / cur_price) * 100.0, 2)
                if 0.2 <= y_pct <= 25.0:
                    cur_yield = y_pct
                    src = "자동(Yahoo)"
        except Exception:
            pass

    # 3순위: Yahoo trailingAnnualDividendYield (0.055 또는 5.5 정규화)
    if cur_yield is None:
        try:
            raw_y = info.get("trailingAnnualDividendYield")
            if raw_y is not None and isinstance(raw_y, (int, float)) and raw_y > 0 and not math.isnan(raw_y):
                y_pct = round(float(raw_y) * 100.0 if raw_y <= 0.30 else float(raw_y), 2)
                if 0.2 <= y_pct <= 25.0:
                    cur_yield = y_pct
                    src = "자동(Yahoo)"
        except Exception:
            pass

    if cur_yield is None:
        cur_yield = fallback_yield

    # 5년 평균 배당수익률: Yahoo Statistics fiveYearAvgDividendYield 우선, 없으면 config 기준값
    avg_5y = fallback_5y_avg
    try:
        y5 = info.get("fiveYearAvgDividendYield")
        if y5 is not None and isinstance(y5, (int, float)) and not math.isnan(y5):
            y5_pct = round(float(y5) * 100.0 if 0 < y5 <= 0.30 else float(y5), 2)
            if 0.3 <= y5_pct <= 20.0:
                avg_5y = y5_pct
    except Exception:
        pass

    return cur_yield, avg_5y, src


def compute_mstr_mnav(mnav_cfg, mstr_price, btc_price):
    """MSTR mNAV 계산: 보유 BTC·희석주식수 입력 시 BTC 시세 연동 자동 계산, 미입력 시 manual_mnav 사용"""
    btc_holdings = mnav_cfg.get("btc_holdings")
    shares_m = mnav_cfg.get("diluted_shares_m")
    net_debt_m = float(mnav_cfg.get("net_debt_usd_m") or 0.0)
    if (
        btc_holdings and shares_m and btc_price and
        btc_holdings > 0 and shares_m > 0 and btc_price > 0 and mstr_price > 0
    ):
        ev_m = max((mstr_price * float(shares_m)) + net_debt_m, 0.0)
        btc_nav_m = (float(btc_holdings) * float(btc_price)) / 1_000_000.0
        if btc_nav_m > 0:
            return round(ev_m / btc_nav_m, 2), "자동(BTC연동)"
    return round(float(mnav_cfg.get("manual_mnav") or 1.8), 2), "수동/기준"


def resolve_growth_target(stock_cfg, default_cap=60.0):
    """성장주 목표주가: eps_fwd & target_multiple_raw가 있으면 PER 상한(60배 캡) 자동 적용"""
    cap = float(stock_cfg.get("target_pe_cap") or default_cap)
    eps_fwd = stock_cfg.get("eps_fwd")
    raw_mult = stock_cfg.get("target_multiple_raw")
    if eps_fwd is not None and raw_mult is not None and eps_fwd > 0 and raw_mult > 0:
        applied_mult = min(float(raw_mult), cap)
        capped = float(raw_mult) > cap
        return round(float(eps_fwd) * applied_mult, 2), round(applied_mult, 1), capped
    tgt = stock_cfg.get("target_price")
    return (round(float(tgt), 2) if tgt is not None else None), None, False


# ==========================================================
# 메인 실행 로직
# ==========================================================
def run_update():
    print("==============================================")
    print("  동원님 매매 판독기 자동 수집 시작 (v5)")
    print("==============================================")

    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        config = json.load(f)

    if os.path.exists(HISTORY_PATH):
        with open(HISTORY_PATH, "r", encoding="utf-8") as f:
            history = json.load(f)
    else:
        history = {"config_meta": config.get("meta", {}), "snapshots": []}

    meta_cfg = config.get("meta", {})
    pe_upper_mult = float(meta_cfg.get("pe_band_upper_multiplier", 1.2))
    default_pe_cap = float(meta_cfg.get("growth_target_pe_cap", 60.0))

    mkt_cfg = config["market_baseline"]
    con_cfg = config["contrarian_manual_fallback"]
    stocks = config["stocks"]

    has_crypto = any(s.get("group") == "crypto" for s in stocks)
    fetch_tickers = list({s.get("fetch_ticker", s["ticker"]) for s in stocks} | {"SPY"} | ({"BTC-USD"} if has_crypto else set()))

    print(f"[1/4] {len(fetch_tickers)}개 티커 주가·차트 데이터 수집 중...")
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

    btc_price = None
    if has_crypto:
        btc_s = get_close_series("BTC-USD")
        if not btc_s.empty:
            btc_price = round(float(btc_s.iloc[-1]), 2)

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

    vix_val, vix_src = fetch_vix(con_cfg["vix"])
    hy_val, hy_low, hy_high3m, hy_src = fetch_fred_hy_spread(con_cfg["hy_spread"], con_cfg["hy_spread_1y_low"])
    bb_val, bb_src = fetch_aaii_spread(con_cfg["bull_bear_spread"])
    pc_val, pc_src = fetch_cboe_put_call(con_cfg["put_call_ratio"])
    md_val, md_src = fetch_finra_margin_debt(con_cfg["margin_debt_yoy"])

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
    print(f"  -> 시장P/E: {market_pe} ({market_pe_score}점) | AAII: {bb_val}% ({bb_src}) | P/C: {pc_val} ({pc_src}) | VIX: {vix_val} ({vix_src}) | Margin: {md_val}% ({md_src}) | HY: {hy_val}% ({hy_src})")

    print("[3/4] 성격별 4그룹(성장·배당·ETF·코인) 개별 채점 중...")
    items = []
    for s in stocks:
        tkr = s["ticker"]
        ftkr = s.get("fetch_ticker", tkr)
        grp = s.get("group") or ("etf" if s.get("is_etf") else "growth")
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

        # 공통 P/E 밴드 상한 = 5년 평균 × 1.2
        pe_low = float(s["pe_band_low"])
        pe_avg = float(s["pe_band_avg"])
        pe_upper = round(pe_avg * pe_upper_mult, 2)
        cur_pe = round(s["base_pe"] * (cur_price / s["base_price"]), 2) if s.get("base_price") else s["base_pe"]

        # 차트 점수 (시장 200일 + 시장 50일 + 종목 200일 + RSI; ETF는 완화 RSI 적용)
        sc_sma50 = score_sma50(sma50_disp)
        sc_sma200 = score_sma200(sma200_disp)
        sc_rsi = score_rsi_etf(rsi_val) if grp == "etf" else score_rsi(rsi_val)
        sc_chart = round((mkt_sma200_score + mkt_sma50_score + sc_sma200 + sc_rsi) / 4.0, 2)

        # 성격별 적정주가(밸류에이션) 채점
        sc_pe = None
        peg_val, peg_src, sc_peg = None, None, None
        target_price, applied_mult, target_capped = None, None, False
        upside_pct, sc_up = None, None
        div_yield, div_5y_avg, div_src, sc_div = None, None, None, None
        mnav_val, mnav_src, sc_mnav = None, None, None

        if grp == "growth":
            yf_obj = yf.Ticker(ftkr)
            try:
                info = yf_obj.info or {}
            except Exception:
                info = {}
            sc_pe = score_pe_band(cur_pe, pe_low, pe_avg, pe_upper_mult)
            peg_val, peg_src = fetch_yahoo_peg(info, s.get("fallback_peg", 1.5))
            sc_peg = score_peg(peg_val)
            target_price, applied_mult, target_capped = resolve_growth_target(s, default_pe_cap)
            if target_price is not None and cur_price > 0:
                upside_ratio = (target_price - cur_price) / cur_price
                upside_pct = round(upside_ratio * 100, 1)
                sc_up = score_upside(upside_ratio)
            else:
                sc_up = 3
            sc_val = round((market_pe_score + sc_pe + sc_peg + sc_up) / 4.0, 2)

        elif grp == "dividend":
            yf_obj = yf.Ticker(ftkr)
            try:
                info = yf_obj.info or {}
            except Exception:
                info = {}
            sc_pe = score_pe_band(cur_pe, pe_low, pe_avg, pe_upper_mult)
            div_yield, div_5y_avg, div_src = fetch_dividend_metrics(
                yf_obj,
                info,
                cur_price,
                float(s.get("fallback_div_yield", 3.5)),
                float(s.get("div_yield_5y_avg", 3.5)),
            )
            sc_div = score_dividend_yield(div_yield, div_5y_avg)
            # 배당·리츠: 시장 P/E + P/E 밴드(평균×1.2) + 5년 평균 대비 배당수익률 (3항목 평균)
            sc_val = round((market_pe_score + sc_pe + sc_div) / 3.0, 2)

        elif grp == "etf":
            sc_pe = score_pe_band(cur_pe, pe_low, pe_avg, pe_upper_mult)
            # 지수 ETF: 임의 고정 PEG·목표가 제거 -> 시장 P/E + ETF P/E 밴드 (2항목 평균)
            sc_val = round((market_pe_score + sc_pe) / 2.0, 2)

        elif grp == "crypto":
            mnav_val, mnav_src = compute_mstr_mnav(s.get("mnav_config", {}), cur_price, btc_price)
            sc_mnav = score_mnav(mnav_val)
            # 코인주(MSTR): 적자 목표가·P/E·PEG 제외 -> 시장 P/E + mNAV (2항목 평균)
            sc_val = round((market_pe_score + sc_mnav) / 2.0, 2)

        else:
            sc_pe = score_pe_band(cur_pe, pe_low, pe_avg, pe_upper_mult)
            sc_val = round((market_pe_score + sc_pe) / 2.0, 2)

        sc_total = round((sc_chart + sc_val + contrarian_total) / 3.0, 2)

        items.append({
            "ticker": tkr,
            "fetch_ticker": ftkr,
            "name": s["name"],
            "sector": s["sector"],
            "group": grp,
            "holding": s["holding"],
            "is_etf": (grp == "etf"),
            "price": cur_price,
            "sma50_disp": sma50_disp,
            "sma200_disp": sma200_disp,
            "rsi": rsi_val,
            "pe_low": pe_low,
            "pe_avg": pe_avg,
            "pe_upper": pe_upper,
            "cur_pe": cur_pe,
            "peg": peg_val,
            "peg_source": peg_src,
            "target_price": target_price,
            "target_applied_mult": applied_mult,
            "target_capped": target_capped,
            "upside_pct": upside_pct,
            "div_yield": div_yield,
            "div_5y_avg": div_5y_avg,
            "div_source": div_src,
            "mnav": mnav_val,
            "mnav_source": mnav_src,
            "btc_price": btc_price if grp == "crypto" else None,
            "scores": {
                "sma50": sc_sma50,
                "sma200": sc_sma200,
                "rsi": sc_rsi,
                "chart": sc_chart,
                "pe_band": sc_pe,
                "peg": sc_peg,
                "upside": sc_up,
                "div_yield": sc_div,
                "mnav": sc_mnav,
                "valuation": sc_val,
                "contrarian": contrarian_total,
                "total": sc_total
            },
            "note": s.get("note", "")
        })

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
            "sma50_source": breadth_source,
            "btc_price": btc_price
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
