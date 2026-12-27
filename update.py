#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
동원님 매매 판독기 자동 수집 & 채점 엔진 v5.3 (로컬 PC / GitHub Actions 공용)
- 시장 비중 구조: 기존 유지 (차트·적정주가·역발상 1/3씩, 차트 내 시장이평 2개, 적정주가 내 시장 P/E 1개)
- P/E 밴드 상한 완화: 5년 저점 ~ (5년 평균 × 1.2)
- 종목 성격별 4그룹 맞춤 판독:
    * growth (성장·빅테크 9종목): 기존 3대 판독기 + 목표주가 적정배수 PER 60배 캡 적용
    * dividend (배당·리츠 3종목): PEG·성장 목표가 제외 -> 시장 P/E + P/E 밴드(평균×1.2) + 5년 평균 대비 현재 배당률 (3항목)
    * etf (지수 ETF 2종목): 차트 RSI 30 이하 공포 완화 + 적정주가는 시장 P/E + ETF P/E 밴드(평균×1.2) (2항목)
    * crypto (코인주 MSTR): 적자 목표가·P/E·PEG 제외 -> 시장 P/E + mNAV 기준 (2항목)
- 8개 매크로 완전 자동화 강화:
    * 시장 200일·50일 상회: Finviz -> S&P 500 전 종목 yfinance 직접 계산(자동(S&P500계산))
    * HY Spread: FRED 공식 API(FRED_API_KEY) 1순위 -> DBnomics -> FRED TXT -> FRED CSV -> FRED HTML -> YCharts (6중)
    * Margin Debt: YCharts 월간 수동 확인 모드 (30일 주기 상단 배너 알림 + 대시보드 원클릭 저장)
    * AAII · CBOE Put/Call · VIX · SPY연동 시장P/E 자동 재시도
- 수집 상태 추적(health) & 상단 자동 경고 배너(alerts) 생성:
    * 자동 수집 성공 시 경고 없음
    * 실패 시 직전 자동값 유지 또는 수동 보정값 우선 반영 + 기간/연속실패 초과 시 경고 배너 자동 생성
"""

import os
import re
import io
import time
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
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

MONTH_MAP = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}

# 외부 CSV 접근이 모두 막혔을 때를 대비한 S&P 500 핵심 대표 100종목 폴백
SP500_FALLBACK_100 = [
    "AAPL", "MSFT", "NVDA", "AMZN", "META", "GOOGL", "GOOG", "BRK-B", "AVGO", "TSLA",
    "LLY", "JPM", "WMT", "UNH", "V", "XOM", "ORCL", "MA", "COST", "HD",
    "PG", "NFLX", "JNJ", "BAC", "ABBV", "CRM", "CVX", "KO", "TMUS", "MRK",
    "AMD", "PEP", "LIN", "ACN", "CSCO", "ADBE", "TMO", "MCD", "ABT", "IBM",
    "WFC", "GE", "NOW", "PM", "QCOM", "CAT", "TXN", "ISRG", "INTU", "VZ",
    "DIS", "GS", "AMGN", "RTX", "SPGI", "BKNG", "PFE", "MS", "T", "NEE",
    "AXP", "BLK", "UBER", "LOW", "HON", "UNP", "SYK", "PGR", "LMT", "ETN",
    "COP", "C", "TJX", "BSX", "DE", "VRTX", "SCHW", "BA", "AMAT", "ADP",
    "PANW", "PLD", "MMC", "ADI", "CB", "GILD", "FI", "SBUX", "MU", "MDT",
    "BMY", "LRCX", "SO", "KLAC", "CME", "ANET", "CI", "DUK", "ICE", "INTC",
]

METRIC_REFS = {
    "market_pe": ("Multpl S&P P/E", "https://www.multpl.com/s-p-500-pe-ratio", "mMktPe"),
    "sma200": ("Barchart $MMTH", "https://www.barchart.com/stocks/quotes/$MMTH", "mSma200"),
    "sma50": ("Barchart $MMFI", "https://www.barchart.com/stocks/quotes/$MMFI", "mSma50"),
    "bull_bear": ("AAII 설문 확인", "https://www.aaii.com/sentimentsurvey", "mBullBear"),
    "put_call": ("CBOE 일간 통계", "https://www.cboe.com/us/options/market_statistics/daily/", "mPutCall"),
    "vix": ("Yahoo ^VIX", "https://finance.yahoo.com/quote/%5EVIX/", "mVix"),
    "margin_debt": ("YCharts 빚투 전년비 확인", "https://ycharts.com/indicators/finra_margin_debt", "mMargin"),
    "hy_spread": ("FRED HY Spread", "https://fred.stlouisfed.org/series/BAMLH0A0HYM2", "mHy"),
}


def http_get(url, timeout=20, retries=2, extra_headers=None):
    hdrs = dict(HEADERS)
    if extra_headers:
        hdrs.update(extra_headers)
    last_err = None
    for attempt in range(retries + 1):
        try:
            res = requests.get(url, headers=hdrs, timeout=timeout)
            res.raise_for_status()
            return res
        except Exception as e:
            last_err = e
            if attempt < retries:
                time.sleep(1.5 * (attempt + 1))
    raise last_err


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
    if rsi >= 70: return 5
    if rsi >= 60: return 4
    if rsi > 40: return 3
    if rsi > 30: return 2
    return 1


def score_market_pe(mpe):
    if mpe >= 22: return 5
    if mpe >= 21: return 4
    if mpe >= 19: return 3
    if mpe >= 18: return 2
    return 1


def score_pe_band(cur_pe, low, avg, upper_mult=1.2):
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
    if not avg_5y_yield or avg_5y_yield <= 0:
        return 3
    ratio = cur_yield / avg_5y_yield
    if ratio >= 1.20: return 1
    if ratio >= 1.08: return 2
    if ratio >= 0.92: return 3
    if ratio >= 0.80: return 4
    return 5


def score_mnav(mnav):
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
# 날짜 파서 및 일수 계산 유틸
# ==========================================================
def days_between(date_str_a, date_str_b):
    if not date_str_a or not date_str_b:
        return 999
    try:
        da = datetime.date.fromisoformat(str(date_str_a)[:10])
        db = datetime.date.fromisoformat(str(date_str_b)[:10])
        return max(0, (db - da).days)
    except Exception:
        return 999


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


def parse_fred_txt(raw_text):
    vals = []
    for line in raw_text.splitlines():
        m = re.match(r"^\s*(20\d{2}-\d{2}-\d{2})\s+([0-9]+(?:\.[0-9]+)?)\s*$", line)
        if m:
            vals.append(float(m.group(2)))
    if not vals:
        return None
    recent = vals[-252:]
    latest = round(recent[-1], 2)
    low_1y = round(min(recent), 2)
    high_3m = round(max(vals[-63:]), 2)
    return latest, low_1y, high_3m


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
# 외부 시장/역발상/종목 데이터 수집기 (전 항목 다중 자동화)
# ==========================================================
def fetch_fred_hy_spread(fallback_val, fallback_low):
    # 0순위 (최우선·차단 0%): FRED 공식 API (GitHub Secrets: FRED_API_KEY)
    fred_api_key = os.environ.get("FRED_API_KEY", "").strip()
    if fred_api_key:
        try:
            api_url = (
                "https://api.stlouisfed.org/fred/series/observations"
                f"?series_id=BAMLH0A0HYM2&api_key={fred_api_key}"
                "&file_type=json&sort_order=desc&limit=320"
            )
            res = http_get(api_url, timeout=20, retries=2)
            obs = res.json().get("observations", [])
            vals = []
            for row in obs:
                raw_v = str(row.get("value", "")).strip()
                if raw_v and raw_v != ".":
                    try:
                        vals.append(float(raw_v))
                    except ValueError:
                        pass
            if vals:
                # desc로 받았으므로 오래된 순 -> 최신 순으로 뒤집기
                vals.reverse()
                recent = vals[-252:]
                latest = round(recent[-1], 2)
                low_1y = round(min(recent), 2)
                high_3m = round(max(vals[-63:]), 2)
                return latest, low_1y, high_3m, "자동(FRED API)", True
        except Exception as e:
            print(f"  [HY 0순위 FRED 공식 API 실패] {e}")
    else:
        print("  [참고] FRED_API_KEY 미설정 -> 키리스 백업 경로로 HY Spread 수집 시도")

    # 1순위: DBnomics API (FRED 공식 미러)
    try:
        db_url = "https://api.dbnomics.world/v22/series/FRED/BAMLH0A0HYM2?observations=1"
        res = http_get(db_url, timeout=20, retries=2)
        payload = res.json()
        docs = payload.get("series", {}).get("docs", [])
        if docs:
            vals = [float(v) for v in docs[0].get("value", []) if isinstance(v, (int, float)) and not math.isnan(v)]
            if vals:
                recent = vals[-252:]
                latest = round(recent[-1], 2)
                low_1y = round(min(recent), 2)
                high_3m = round(max(vals[-63:]), 2)
                return latest, low_1y, high_3m, "자동(FRED)", True
    except Exception as e:
        print(f"  [HY 1순위 DBnomics 실패] {e}")

    # 2순위: FRED 순수 텍스트 데이터 (가장 가볍고 안정적)
    try:
        res = http_get("https://fred.stlouisfed.org/data/BAMLH0A0HYM2.txt", timeout=25, retries=2)
        parsed = parse_fred_txt(res.text)
        if parsed:
            latest, low_1y, high_3m = parsed
            return latest, low_1y, high_3m, "자동(FRED)", True
    except Exception as e:
        print(f"  [HY 2순위 FRED TXT 실패] {e}")

    # 3순위: FRED CSV
    start_date = (datetime.date.today() - datetime.timedelta(days=450)).strftime("%Y-%m-%d")
    csv_url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id=BAMLH0A0HYM2&cosd={start_date}"
    try:
        res = http_get(csv_url, timeout=25, retries=2)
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
                return latest, low_1y, high_3m, "자동(FRED)", True
    except Exception as e:
        print(f"  [HY 3순위 FRED CSV 실패] {e}")

    # 4순위: FRED HTML
    try:
        res = http_get("https://fred.stlouisfed.org/series/BAMLH0A0HYM2", timeout=25, retries=1)
        m = re.search(r"series-meta-observation-value[^>]*>\s*([0-9]+(?:\.[0-9]+)?)", res.text, re.I)
        if not m:
            plain = html.unescape(re.sub(r"<[^>]+>", " ", res.text))
            m = re.search(r"\b20\d{2}-\d{2}-\d{2}\s*:\s*([0-9]+(?:\.[0-9]+)?)", plain)
        if m:
            return round(float(m.group(1)), 2), fallback_low, None, "자동(FRED)", True
    except Exception as e:
        print(f"  [HY 4순위 FRED HTML 실패] {e}")

    # 5순위: YCharts
    try:
        res = http_get("https://ycharts.com/indicators/us_high_yield_master_ii_option_adjusted_spread", timeout=20, retries=1)
        plain = html.unescape(re.sub(r"<[^>]+>", " ", res.text))
        m = re.search(r"current level of\s+([0-9]+(?:\.[0-9]+)?)%", plain, re.I)
        if m:
            return round(float(m.group(1)), 2), fallback_low, None, "자동(YCharts)", True
    except Exception as e:
        print(f"  [HY 5순위 YCharts 실패] {e}")

    return fallback_val, fallback_low, None, "수동/유지", False


def fetch_finra_margin_debt(fallback_val):
    discovered_xlsx_urls = []
    finra_page = "https://www.finra.org/rules-guidance/key-topics/margin-accounts/margin-statistics"
    try:
        res = http_get(finra_page, timeout=25, retries=2)
        for href in re.findall(r'href="([^"]*margin[^"]*\.xlsx)"', res.text, re.I):
            full = href if href.startswith("http") else "https://www.finra.org" + href
            discovered_xlsx_urls.append(full)
        parsed = parse_finra_html_table(res.text)
        if parsed:
            yoy, ym = parsed
            return yoy, f"자동(FINRA {ym[2:]})", True
    except Exception as e:
        print(f"  [Margin 1순위 FINRA HTML 실패] {e}")

    xlsx_candidates = list(dict.fromkeys(
        discovered_xlsx_urls + ["https://www.finra.org/sites/default/files/2021-03/margin-statistics.xlsx"]
    ))
    for url in xlsx_candidates:
        try:
            res = http_get(url, timeout=25, retries=1)
            parsed = parse_finra_xlsx_bytes(res.content)
            if parsed:
                yoy, ym = parsed
                return yoy, f"자동(FINRA {ym[2:]})", True
        except Exception as e:
            print(f"  [Margin 2순위 FINRA XLSX 실패 ({url})] {e}")

    try:
        res = http_get("https://ycharts.com/indicators/finra_margin_debt", timeout=20, retries=1)
        plain = html.unescape(re.sub(r"<[^>]+>", " ", res.text))
        m = re.search(r"and\s+([+-]?[0-9]+(?:\.[0-9]+)?)%\s+from one year ago", plain, re.I)
        if m:
            return round(float(m.group(1)), 2), "자동(YCharts)", True
    except Exception as e:
        print(f"  [Margin 3순위 YCharts 실패] {e}")

    return fallback_val, "수동/월간", False


def fetch_vix(fallback_val):
    try:
        hist = yf.Ticker("^VIX").history(period="10d")
        if not hist.empty:
            val = round(float(hist["Close"].dropna().iloc[-1]), 2)
            return val, "자동(Yahoo)", True
    except Exception as e:
        print(f"  [참고] VIX 조회 실패 -> 백업값 사용 ({e})")
    return fallback_val, "수동/유지", False


def fetch_sp500_tickers():
    csv_urls = [
        "https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv",
        "https://raw.githubusercontent.com/fja05680/sp500/master/sp500.csv",
    ]
    for url in csv_urls:
        try:
            res = http_get(url, timeout=15, retries=1)
            df = pd.read_csv(io.StringIO(res.text))
            col = next((c for c in df.columns if c.lower() in ("symbol", "ticker")), df.columns[0])
            tickers = [
                str(t).strip().upper().replace(".", "-")
                for t in df[col].dropna().tolist()
                if str(t).strip()
            ]
            tickers = list(dict.fromkeys(tickers))
            if len(tickers) >= 300:
                return tickers, "S&P500"
        except Exception as e:
            print(f"  [S&P500 목록 조회 실패 ({url})] {e}")
    return list(SP500_FALLBACK_100), "S&P100"


def compute_sp500_breadth_yfinance():
    """S&P 500 전 종목 일봉을 청크 다운로드해 200일·50일선 상회 비율(%)을 직접 계산"""
    tickers, tag = fetch_sp500_tickers()
    above_200 = 0
    total_200 = 0
    above_50 = 0
    total_50 = 0

    chunk_size = 100
    for start in range(0, len(tickers), chunk_size):
        chunk = tickers[start:start + chunk_size]
        try:
            df = yf.download(
                chunk,
                period="15mo",
                interval="1d",
                auto_adjust=True,
                progress=False,
                threads=True,
            )
            if df is None or df.empty:
                continue
            closes = df["Close"] if "Close" in df else df
            if isinstance(closes, pd.Series):
                closes = closes.to_frame(name=chunk[0])
            for col in closes.columns:
                s = closes[col].dropna()
                n = len(s)
                if n >= 50:
                    last_p = float(s.iloc[-1])
                    if last_p > float(s.tail(50).mean()):
                        above_50 += 1
                    total_50 += 1
                if n >= 200:
                    last_p = float(s.iloc[-1])
                    if last_p > float(s.tail(200).mean()):
                        above_200 += 1
                    total_200 += 1
        except Exception as e:
            print(f"  [S&P500 청크 {start}~{start+len(chunk)} 실패] {e}")

    if total_200 >= 50 and total_50 >= 50:
        pct200 = round((above_200 / total_200) * 100.0, 1)
        pct50 = round((above_50 / total_50) * 100.0, 1)
        return pct200, pct50, f"자동({tag}계산)", True
    return None


def fetch_market_breadth(fb_200, fb_50):
    # 1순위: Finviz (빠름)
    try:
        res = http_get("https://finviz.com/", timeout=15, retries=1)
        text = res.text
        m50 = re.search(r"SMA50.*?Above\s*([0-9]+(?:\.[0-9]+)?)%", text, re.S | re.I)
        m200 = re.search(r"SMA200.*?Above\s*([0-9]+(?:\.[0-9]+)?)%", text, re.S | re.I)
        if m50 and m200:
            return round(float(m200.group(1)), 1), round(float(m50.group(1)), 1), "자동(Finviz)", True
    except Exception as e:
        print(f"  [Breadth 1순위 Finviz 실패 -> S&P500 직접 계산 전환] {e}")

    # 2순위: S&P 500 전 종목 yfinance 직접 계산 (GitHub Actions 차단 없음)
    try:
        calc = compute_sp500_breadth_yfinance()
        if calc:
            return calc
    except Exception as e:
        print(f"  [Breadth 2순위 S&P500 직접 계산 실패] {e}")

    return fb_200, fb_50, "수동/유지", False


def fetch_aaii_spread(fallback_val):
    try:
        res = http_get("https://www.aaii.com/sentimentsurvey", timeout=15, retries=2)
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
                return val, "자동(AAII)", True

        m_tri = re.search(
            r"Bullish\s+([0-9]{1,2}\.[0-9])%.*?Neutral\s+([0-9]{1,2}\.[0-9])%.*?Bearish\s+([0-9]{1,2}\.[0-9])%",
            text,
            re.I,
        )
        if m_tri:
            b, n, br = float(m_tri.group(1)), float(m_tri.group(2)), float(m_tri.group(3))
            if 98.0 <= (b + n + br) <= 102.0:
                return round(b - br, 1), "자동(AAII)", True

        m_row = re.search(
            r"\b\d{1,2}/\d{1,2}/20\d{2}\s+([0-9]{1,2}\.[0-9])%\s+([0-9]{1,2}\.[0-9])%\s+([0-9]{1,2}\.[0-9])%",
            text,
        )
        if m_row:
            b, n, br = float(m_row.group(1)), float(m_row.group(2)), float(m_row.group(3))
            if 98.0 <= (b + n + br) <= 102.0:
                return round(b - br, 1), "자동(AAII)", True
    except Exception as e:
        print(f"  [참고] AAII 조회 실패 -> 백업값 사용 ({e})")
    return fallback_val, "수동/유지", False


def fetch_cboe_put_call(fallback_val):
    try:
        res = http_get("https://www.cboe.com/us/options/market_statistics/daily/", timeout=15, retries=2)
        m = re.search(r"EQUITY\s+PUT/CALL\s+RATIO[^0-9]{0,120}([0-9]\.[0-9]{2})", res.text, re.I)
        if m:
            return round(float(m.group(1)), 2), "자동(CBOE)", True
    except Exception as e:
        print(f"  [참고] CBOE Put/Call 조회 실패 -> 백업값 사용 ({e})")
    return fallback_val, "수동/유지", False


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
    cur_yield = None
    src = "수동/유지"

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
# 자동/수동 값 우선순위 결정 & 경고 배너 생성 로직
# ==========================================================
def resolve_metric(
    key,
    label,
    auto_ok,
    auto_val,
    auto_src,
    cfg_val,
    manual_date,
    prev_health_map,
    today_str,
    stale_days,
    is_monthly=False,
):
    prev = (prev_health_map or {}).get(key, {})
    prev_streak = int(prev.get("fail_streak") or 0)
    prev_last_auto = prev.get("last_auto_date")
    prev_val = prev.get("value")

    if auto_ok:
        entry = {
            "auto_ok": True,
            "fail_streak": 0,
            "last_auto_date": today_str,
            "manual_date": manual_date,
            "value": auto_val,
            "source": auto_src,
        }
        return auto_val, auto_src, entry, None

    fail_streak = prev_streak + 1
    if manual_date and (not prev_last_auto or str(manual_date) >= str(prev_last_auto)):
        final_val = cfg_val
        short_d = str(manual_date)[5:10].replace("-", "/")
        final_src = f"수동({short_d})"
    elif prev_val is not None and prev_last_auto:
        final_val = prev_val
        final_src = "유지(직전자동)"
    else:
        final_val = cfg_val
        final_src = "수동/월간" if is_monthly else "수동/유지"

    entry = {
        "auto_ok": False,
        "fail_streak": fail_streak,
        "last_auto_date": prev_last_auto,
        "manual_date": manual_date,
        "value": final_val,
        "source": final_src,
    }

    days_manual = days_between(manual_date, today_str)
    days_auto = days_between(prev_last_auto, today_str)
    freshest_days = min(days_manual, days_auto)
    limit = int(stale_days.get("monthly", 35) if is_monthly else stale_days.get("daily", 7))

    alert = None
    ref_name, ref_url, input_id = METRIC_REFS.get(key, ("확인", "", ""))

    if is_monthly:
        if freshest_days >= limit or (prev_last_auto is None and manual_date is None):
            reason = (
                f"월간 자동 수집 실패 ({freshest_days}일 미갱신)"
                if freshest_days < 999
                else "월간 자동 수집 실패 · 최신 발표값 확인 필요"
            )
            alert = {
                "key": key,
                "label": label,
                "level": "warn",
                "reason": reason,
                "current_value": final_val,
                "fail_streak": fail_streak,
                "ref_name": ref_name,
                "ref_url": ref_url,
                "input_id": input_id,
            }
    else:
        if days_manual >= limit:
            if fail_streak >= 3 or (prev_last_auto is None and manual_date is None):
                reason = (
                    f"{fail_streak}회 연속 자동 수집 실패"
                    if fail_streak >= 2
                    else "자동 수집 실패 · 수동 보정 필요"
                )
                alert = {
                    "key": key,
                    "label": label,
                    "level": "error" if fail_streak >= 3 else "warn",
                    "reason": reason,
                    "current_value": final_val,
                    "fail_streak": fail_streak,
                    "ref_name": ref_name,
                    "ref_url": ref_url,
                    "input_id": input_id,
                }
            elif fail_streak >= 1 and days_auto >= 3:
                alert = {
                    "key": key,
                    "label": label,
                    "level": "warn",
                    "reason": f"자동 수집 실패 (마지막 갱신 후 {days_auto}일 경과)",
                    "current_value": final_val,
                    "fail_streak": fail_streak,
                    "ref_name": ref_name,
                    "ref_url": ref_url,
                    "input_id": input_id,
                }

    return final_val, final_src, entry, alert



# ==========================================================
# 분기 말 실적 일괄 보정 알림 판정 (매년 3·6·9·12월 trigger_day 이후)
# ==========================================================
def compute_quarterly_status(today_str, q_cfg):
    q_cfg = q_cfg or {}
    trigger_day = int(q_cfg.get("trigger_day") or 25)
    last_completed = str(q_cfg.get("last_completed_quarter") or "2026-Q4").strip()
    last_updated = q_cfg.get("last_updated_date")

    try:
        today_dt = datetime.date.fromisoformat(str(today_str)[:10])
    except Exception:
        today_dt = datetime.date.today()

    # 분기 말 알림 일정 생성 (전년 ~ 내년)
    schedule = []
    for y in (today_dt.year - 1, today_dt.year, today_dt.year + 1):
        for q_idx, mon in ((1, 3), (2, 6), (3, 9), (4, 12)):
            trig = datetime.date(y, mon, min(trigger_day, 28))
            schedule.append((trig, f"{y}-Q{q_idx}", y, q_idx, mon))
    schedule.sort(key=lambda x: x[0])

    past_or_today = [item for item in schedule if item[0] <= today_dt]
    future = [item for item in schedule if item[0] > today_dt]

    latest_trig, latest_q, latest_y, latest_qi, latest_m = past_or_today[-1]
    next_trig, next_q, next_y, next_qi, next_m = future[0]

    is_due = last_completed < latest_q
    status = {
        "due": is_due,
        "latest_due_quarter": latest_q,
        "latest_trigger_date": latest_trig.isoformat(),
        "last_completed_quarter": last_completed,
        "last_updated_date": last_updated,
        "next_quarter": next_q,
        "next_trigger_date": next_trig.isoformat(),
        "trigger_day": trigger_day,
    }

    alert = None
    if is_due:
        alert = {
            "key": "quarterly_earnings",
            "action_type": "quarterly",
            "label": f"분기 실적 일괄 보정 ({latest_y}년 {latest_qi}분기)",
            "level": "warn",
            "reason": f"{latest_m}월 분기 말 정기 업데이트 시점 · 15개 종목 NTM P/E·선행 EPS 일괄 확인 후 저장",
            "current_value": f"직전 완료: {last_completed}",
            "fail_streak": 0,
            "ref_name": "Koyfin 확인",
            "ref_url": "https://app.koyfin.com/",
            "input_id": "",
        }
    return status, alert

# ==========================================================
# 메인 실행 로직
# ==========================================================
def run_update():
    print("==============================================")
    print("  동원님 매매 판독기 자동 수집 시작 (v5.3)")
    print("==============================================")

    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        config = json.load(f)

    if os.path.exists(HISTORY_PATH):
        with open(HISTORY_PATH, "r", encoding="utf-8") as f:
            history = json.load(f)
    else:
        history = {"config_meta": config.get("meta", {}), "snapshots": []}

    kst_now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9)))
    today_str = kst_now.strftime("%Y-%m-%d")
    updated_str = kst_now.strftime("%Y-%m-%d %H:%M KST")

    prev_snaps = [s for s in history.get("snapshots", []) if s.get("date") != today_str]
    prev_snaps.sort(key=lambda x: x.get("date", ""))
    prev_health_map = prev_snaps[-1].get("health", {}) if prev_snaps else {}

    meta_cfg = config.get("meta", {})
    pe_upper_mult = float(meta_cfg.get("pe_band_upper_multiplier", 1.2))
    default_pe_cap = float(meta_cfg.get("growth_target_pe_cap", 60.0))

    manual_meta = config.get("manual_meta", {})
    manual_dates = manual_meta.get("updated_at", {})
    stale_days = manual_meta.get("stale_days", {"daily": 7, "monthly": 35})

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

    print("[2/4] 8개 시장 지표 및 역발상 판독기 자동 수집 중...")
    health = {}
    alerts = []

    spy_series = get_close_series("SPY")
    spy_price_cur = None
    if not spy_series.empty:
        spy_cur = float(spy_series.iloc[-1])
        spy_price_cur = round(spy_cur, 2)
        mpe_auto = round(mkt_cfg["market_pe_base"] * (spy_cur / mkt_cfg["spy_base_price"]), 2)
        mpe_ok, mpe_src_raw = True, "자동(SPY연동)"
    else:
        spy_price_cur = round(float(mkt_cfg["spy_base_price"]), 2)
        mpe_auto, mpe_ok, mpe_src_raw = mkt_cfg["market_pe_base"], False, "수동/유지"

    market_pe, market_pe_source, health["market_pe"], al = resolve_metric(
        "market_pe", "시장 P/E", mpe_ok, mpe_auto, mpe_src_raw,
        mkt_cfg["market_pe_base"], manual_dates.get("market_pe"), prev_health_map, today_str, stale_days
    )
    if al: alerts.append(al)
    market_pe_score = score_market_pe(market_pe)

    b200_raw, b50_raw, b_src_raw, b_ok = fetch_market_breadth(
        mkt_cfg["manual_market_sma200_pct"], mkt_cfg["manual_market_sma50_pct"]
    )
    sma200_pct, sma200_src, health["sma200"], al = resolve_metric(
        "sma200", "시장 200일 상회", b_ok, b200_raw, b_src_raw,
        mkt_cfg["manual_market_sma200_pct"], manual_dates.get("sma200"), prev_health_map, today_str, stale_days
    )
    if al: alerts.append(al)
    sma50_pct, sma50_src, health["sma50"], al = resolve_metric(
        "sma50", "시장 50일 상회", b_ok, b50_raw, b_src_raw,
        mkt_cfg["manual_market_sma50_pct"], manual_dates.get("sma50"), prev_health_map, today_str, stale_days
    )
    if al: alerts.append(al)
    mkt_sma200_score = score_market_sma(sma200_pct)
    mkt_sma50_score = score_market_sma(sma50_pct)

    vix_raw, vix_src_raw, vix_ok = fetch_vix(con_cfg["vix"])
    vix_val, vix_src, health["vix"], al = resolve_metric(
        "vix", "VIX 지수", vix_ok, vix_raw, vix_src_raw,
        con_cfg["vix"], manual_dates.get("vix"), prev_health_map, today_str, stale_days
    )
    if al: alerts.append(al)

    hy_raw, hy_low, hy_high3m, hy_src_raw, hy_ok = fetch_fred_hy_spread(con_cfg["hy_spread"], con_cfg["hy_spread_1y_low"])
    hy_val, hy_src, health["hy_spread"], al = resolve_metric(
        "hy_spread", "HY Spread", hy_ok, hy_raw, hy_src_raw,
        con_cfg["hy_spread"], manual_dates.get("hy_spread"), prev_health_map, today_str, stale_days
    )
    if al:
        if not os.environ.get("FRED_API_KEY", "").strip():
            al["reason"] = al["reason"] + " (GitHub Secrets에 FRED_API_KEY 등록 시 완전 자동화)"
        alerts.append(al)

    bb_raw, bb_src_raw, bb_ok = fetch_aaii_spread(con_cfg["bull_bear_spread"])
    bb_val, bb_src, health["bull_bear"], al = resolve_metric(
        "bull_bear", "Bull/Bear", bb_ok, bb_raw, bb_src_raw,
        con_cfg["bull_bear_spread"], manual_dates.get("bull_bear"), prev_health_map, today_str, stale_days
    )
    if al: alerts.append(al)

    pc_raw, pc_src_raw, pc_ok = fetch_cboe_put_call(con_cfg["put_call_ratio"])
    pc_val, pc_src, health["put_call"], al = resolve_metric(
        "put_call", "Put/Call", pc_ok, pc_raw, pc_src_raw,
        con_cfg["put_call_ratio"], manual_dates.get("put_call"), prev_health_map, today_str, stale_days
    )
    if al: alerts.append(al)

    # Margin Debt (빚투): YCharts 링크 기반 월간 수동 관리 모드 (30일 주기 알림)
    md_val = round(float(con_cfg["margin_debt_yoy"]), 2)
    md_manual_date = manual_dates.get("margin_debt")
    md_limit = int(stale_days.get("monthly", 30))
    md_days = days_between(md_manual_date, today_str)
    if md_manual_date:
        md_short = str(md_manual_date)[5:10].replace("-", "/")
        md_src = f"수동({md_short})"
    else:
        md_src = "수동/월간"

    health["margin_debt"] = {
        "auto_ok": False,
        "manual_only": True,
        "fail_streak": 0,
        "last_auto_date": None,
        "manual_date": md_manual_date,
        "days_since_update": md_days if md_manual_date else None,
        "cycle_days": md_limit,
        "value": md_val,
        "source": md_src,
    }
    if not md_manual_date or md_days >= md_limit:
        ref_name, ref_url, input_id = METRIC_REFS["margin_debt"]
        md_reason = (
            f"월간 갱신 시점 ({md_days}일 경과) · YCharts 전년비(%) 확인 후 입력"
            if md_manual_date
            else "월간 최초 입력 필요 · YCharts 전년비(%) 확인 후 입력"
        )
        alerts.append({
            "key": "margin_debt",
            "label": "Margin Debt (월간)",
            "level": "warn",
            "reason": md_reason,
            "current_value": md_val,
            "fail_streak": 0,
            "ref_name": ref_name,
            "ref_url": ref_url,
            "input_id": input_id,
        })

    # 분기 말 실적 일괄 보정 알림 체크 (매년 3·6·9·12월 25일 이후)
    quarterly_status, q_alert = compute_quarterly_status(today_str, manual_meta.get("quarterly_earnings"))
    if q_alert:
        alerts.insert(0, q_alert)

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
    print(
        f"  -> 시장P/E: {market_pe} ({market_pe_source}) | 200일: {sma200_pct}% ({sma200_src}) | 50일: {sma50_pct}% ({sma50_src})\n"
        f"  -> AAII: {bb_val}% ({bb_src}) | P/C: {pc_val} ({pc_src}) | VIX: {vix_val} ({vix_src}) | Margin: {md_val}% ({md_src}) | HY: {hy_val}% ({hy_src})\n"
        f"  -> 경고 배너 대상: {len(alerts)}건"
    )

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

        pe_low = float(s["pe_band_low"])
        pe_avg = float(s["pe_band_avg"])
        pe_upper = round(pe_avg * pe_upper_mult, 2)
        cur_pe = round(s["base_pe"] * (cur_price / s["base_price"]), 2) if s.get("base_price") else s["base_pe"]

        sc_sma50 = score_sma50(sma50_disp)
        sc_sma200 = score_sma200(sma200_disp)
        sc_rsi = score_rsi_etf(rsi_val) if grp == "etf" else score_rsi(rsi_val)
        sc_chart = round((mkt_sma200_score + mkt_sma50_score + sc_sma200 + sc_rsi) / 4.0, 2)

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
            sc_val = round((market_pe_score + sc_pe + sc_div) / 3.0, 2)

        elif grp == "etf":
            sc_pe = score_pe_band(cur_pe, pe_low, pe_avg, pe_upper_mult)
            sc_val = round((market_pe_score + sc_pe) / 2.0, 2)

        elif grp == "crypto":
            mnav_val, mnav_src = compute_mstr_mnav(s.get("mnav_config", {}), cur_price, btc_price)
            sc_mnav = score_mnav(mnav_val)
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

    new_snapshot = {
        "date": today_str,
        "updated_at": updated_str,
        "market": {
            "market_pe": market_pe,
            "market_pe_score": market_pe_score,
            "market_pe_source": market_pe_source,
            "sma200_pct": sma200_pct,
            "sma200_score": mkt_sma200_score,
            "sma200_source": sma200_src,
            "sma50_pct": sma50_pct,
            "sma50_score": mkt_sma50_score,
            "sma50_source": sma50_src,
            "spy_price": spy_price_cur,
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
        "health": health,
        "quarterly_status": quarterly_status,
        "alerts": alerts,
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

    print(f"완료! 기준일: {updated_str} | 누적 일수: {len(snapshots)}일 | 역발상 점수: {contrarian_total} | 경고: {len(alerts)}건")


if __name__ == "__main__":
    run_update()
