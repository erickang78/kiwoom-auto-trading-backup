"""Read-only KRX top-ten lists by turnover or traded volume."""
import datetime as dt
import math
import re
import threading
import time

from price_api import _call, _client

_CACHE = {}
_LOCK = threading.Lock()
_CACHE_SECONDS = 60
_RANKINGS = {
    "value": {"label": "거래대금", "metric": "trde_amt", "metric_label": "거래대금"},
    "volume": {"label": "거래량", "metric": "trde_qty", "metric_label": "거래량"},
    "surge": {"label": "급상승", "metric": None, "metric_label": ""},
    "drop": {"label": "급하락", "metric": None, "metric_label": ""},
    "popular": {"label": "인기도", "metric": None, "metric_label": ""},
}


def _number(value):
    text = str(value or "0").replace(",", "").strip()
    result = float(text)
    if not math.isfinite(result):
        raise ValueError("invalid_rank_value")
    return result


def _optional_number(value):
    if value is None or not str(value).strip():
        return None
    try:
        return _number(value)
    except (TypeError, ValueError):
        return None


def _change_pct(value):
    result = _optional_number(value)
    # Kiwoom can return zero before a usable daily change is available.
    return None if result == 0 else result


def _stocks(rows, spec, kind, previous=False):
    if not isinstance(rows, list):
        raise RuntimeError("invalid_rank_response")
    stocks = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        match = re.fullmatch(r"A?(\d{6})(?:_[A-Z0-9]+)?", str(row.get("stk_cd", "")))
        if not match:
            continue
        code = match.group(1)
        if code in seen:
            continue
        try:
            raw_metric = abs(_number(row.get(spec["metric"]))) if spec["metric"] else None
            if raw_metric is not None and raw_metric <= 0 and not previous:
                continue
            seen.add(code)
            metric = raw_metric * 1_000_000 if kind == "value" and raw_metric is not None else raw_metric
            if metric is not None and metric <= 0:
                metric = None
            if previous and kind == "value":
                # ka10031 sorts prior-day turnover but does not return the amount.
                metric = None
            raw_price = None if previous or kind == "popular" else _optional_number(row.get("cur_prc"))
            price = abs(raw_price) if raw_price is not None else None
            change = None if previous else _change_pct(row.get("flu_rt"))
        except (TypeError, ValueError):
            continue
        stock = {"code": code, "name": str(row.get("stk_nm") or code)[:120],
                 "price": price, "change_pct": change, "change_basis": "today" if change is not None else None,
                 "metric": metric}
        logo_name = str(row.get("stk_enm") or row.get("stk_eng_nm") or row.get("eng_nm") or "").strip()
        if logo_name:
            stock["logo_name"] = logo_name[:120]
        stocks.append(stock)
        if len(stocks) == 10:
            break
    return stocks


def _enrich_quotes(stocks, client):
    for stock in stocks:
        if stock["price"] is not None and stock["change_pct"] is not None:
            continue
        # Match the broker client's conservative pagination cadence.
        time.sleep(0.3)
        try:
            quote, _ = _call(client, "ka10001", "/api/dostk/stkinfo",
                             {"stk_cd": stock["code"]})
            price = _optional_number(quote.get("cur_prc"))
            change = _change_pct(quote.get("flu_rt"))
            if stock["price"] is None and price is not None:
                stock["price"] = abs(price)
            if stock["change_pct"] is None:
                stock["change_pct"] = change
                if change is not None:
                    stock["change_basis"] = "today"
        except Exception:
            # Keep the ranking visible if an individual quote is unavailable.
            pass
        if stock["change_pct"] is None:
            stock["change_pct"] = _previous_day_change(client, stock["code"])
            if stock["change_pct"] is not None:
                stock["change_basis"] = "previous_trading_day"
    return stocks


def _previous_day_change(client, code):
    """Derive the latest completed session's close-to-close change."""
    try:
        time.sleep(0.3)
        today = dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).strftime("%Y%m%d")
        data, _ = _call(client, "ka10081", "/api/dostk/chart",
                        {"stk_cd": code, "base_dt": today, "upd_stkpc_tp": "1"})
        rows = data.get("stk_dt_pole_chart_qry") or []
        closes = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            date = str(row.get("dt") or "")
            close = _optional_number(row.get("cur_prc"))
            if date < today and close is not None and close > 0:
                closes.append((date, abs(close)))
        closes.sort(key=lambda item: item[0])
        if len(closes) < 2:
            return None
        previous, latest = closes[-2][1], closes[-1][1]
        return round((latest / previous - 1) * 100, 2) if previous > 0 else None
    except Exception:
        return None


def ranking(kind="value"):
    if kind not in _RANKINGS:
        raise ValueError("invalid_ranking_type")
    now = time.monotonic()
    with _LOCK:
        cached = _CACHE.get(kind)
        if cached and now - cached[0] < _CACHE_SECONDS:
            return cached[1]

    spec = _RANKINGS[kind]
    client = _client()
    if kind in ("value", "volume"):
        data, _ = _call(
            client, "ka10030", "/api/dostk/rkinfo",
            {"mrkt_tp": "000", "sort_tp": "3" if kind == "value" else "1",
             "mang_stk_incls": "16", "crd_tp": "0", "trde_qty_tp": "0",
             "pric_tp": "0", "trde_prica_tp": "0", "mrkt_open_tp": "0", "stex_tp": "3"},
        )
        stocks = _stocks(data.get("tdy_trde_qty_upper") or [], spec, kind)
        row_key = "pred_trde_qty_upper"
    elif kind in ("surge", "drop"):
        data, _ = _call(
            client, "ka10027", "/api/dostk/rkinfo",
            {"mrkt_tp": "000", "sort_tp": "1" if kind == "surge" else "3",
             "trde_qty_cnd": "0000", "stk_cnd": "1", "crd_cnd": "0",
             "updown_incls": "1", "pric_cnd": "0", "trde_prica_cnd": "0", "stex_tp": "3"},
        )
        stocks = _stocks(data.get("pred_pre_flu_rt_upper") or [], spec, kind)
        row_key = None
    else:
        data, _ = _call(client, "ka00198", "/api/dostk/stkinfo", {"qry_tp": "4"})
        stocks = _stocks(data.get("item_inq_rank") or [], spec, kind)
        row_key = None
    basis = "today"
    if kind in ("value", "volume") and not stocks:
        # ka10031 provides the prior trading-day ranking. It omits prior-day
        # turnover amounts and price-change fields, so those stay blank.
        previous, _ = _call(
            client, "ka10031", "/api/dostk/rkinfo",
            {"mrkt_tp": "000", "qry_tp": "2" if kind == "value" else "1",
             "rank_strt": "0", "rank_end": "100", "stex_tp": "3"},
        )
        stocks = _stocks(previous.get(row_key) or [], spec, kind, previous=True)
        basis = "previous_trading_day" if stocks else "today"
    if stocks:
        stocks = _enrich_quotes(stocks, client)

    result = {"status": "ok", "market": "KR", "kind": kind, "basis": basis,
              "label": spec["label"], "metric_label": spec["metric_label"],
              "date": (dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).strftime("%Y-%m-%d")
                       if basis == "today" else None),
              "retrieved_at": dt.datetime.now(dt.timezone.utc).isoformat(),
              "stocks": stocks}
    with _LOCK:
        _CACHE[kind] = (time.monotonic(), result)
    return result
