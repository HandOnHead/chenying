# -*- coding: utf-8 -*-
"""行情数据模块：腾讯/新浪免费公开接口双源拉取，自动降级。

主源：腾讯 web.ifzq.gtimg.cn（日K前复权）+ qt.gtimg.cn（实时/名称）
备用：新浪 quotes.sina.cn（日K）
说明：原计划用东方财富接口，但该机器上 push2his.eastmoney.com 被网络拦截
（RemoteDisconnected），故改用腾讯为主、新浪为备。
"""
import re

import requests

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

# 请求策略：先直连（关代理），失败再走系统代理（兼容用户开着代理的场景）
def _get(url, params=None, headers=None, timeout=10):
    last_err = None
    for trust_env in (False, True):
        try:
            s = requests.Session()
            s.trust_env = trust_env
            r = s.get(url, params=params, timeout=timeout,
                      headers=headers or HEADERS)
            r.raise_for_status()
            return r
        except Exception as e:
            last_err = e
    raise last_err


def code_to_symbol(code):
    """A股代码转腾讯/新浪的 sh/sz 前缀格式。
    6/9开头=沪，0/3开头=深；指数代码直接带 SH/SZ 前缀（如 SH000001）。"""
    code = code.strip()
    up = code.upper()
    if up.startswith(("SH", "SZ")):
        return up.lower()
    if code.startswith(("6", "9")):
        return "sh" + code
    if code.startswith(("0", "3")):
        return "sz" + code
    raise ValueError(f"无法识别的A股代码: {code}")


def fetch_kline_tencent(code, count=1000):
    """腾讯日K（前复权）。返回 [(date, open, close, high, low, volume), ...] 升序，失败返回 None。"""
    symbol = code_to_symbol(code)
    r = _get(
        "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
        params={"param": f"{symbol},day,,,{count},qfq"},
    )
    data = r.json()
    node = (data.get("data") or {}).get(symbol)
    if not node:
        return None
    klines = node.get("qfqday") or node.get("day")
    if not klines:
        return None
    rows = []
    for k in klines:
        if len(k) >= 6:
            rows.append((k[0], float(k[1]), float(k[2]), float(k[3]), float(k[4]), float(k[5])))
    return rows if rows else None


def fetch_kline_sina(code, datalen=1023):
    """新浪日K（备用源）。返回同结构的列表，失败返回 None。"""
    symbol = code_to_symbol(code)
    r = _get(
        "https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData",
        params={"symbol": symbol, "scale": "240", "ma": "no", "datalen": str(datalen)},
    )
    arr = r.json()
    if not isinstance(arr, list) or not arr:
        return None
    rows = []
    for item in arr:
        rows.append((
            item["day"],
            float(item["open"]),
            float(item["close"]),
            float(item["high"]),
            float(item["low"]),
            float(item.get("volume", 0)),
        ))
    return rows


def fetch_kline(code):
    """拉取日K线：腾讯主源 → 新浪备用。返回 (rows, source)，都失败时返回 (None, None)。"""
    try:
        rows = fetch_kline_tencent(code)
        if rows:
            return rows, "tencent"
    except Exception:
        pass
    try:
        rows = fetch_kline_sina(code)
        if rows:
            return rows, "sina"
    except Exception:
        pass
    return None, None


def fetch_realtime(code):
    """腾讯实时行情：名称/现价/昨收/涨跌幅。失败返回 None。
    返回: {"code","name","price","prev_close","pct"}"""
    symbol = code_to_symbol(code)
    r = _get("https://qt.gtimg.cn/q=" + symbol,
             headers={**HEADERS, "Referer": "https://gu.qq.com"})
    r.encoding = "gbk"
    text = r.text.strip()
    if "=" not in text:
        return None
    payload = text.split("=", 1)[1].strip().strip(";").strip('"')
    f = payload.split("~")
    if len(f) < 35:
        return None
    return {
        "code": code,
        "name": f[1],
        "price": float(f[3]),
        "prev_close": float(f[4]),
        "pct": float(f[32]),
    }


def _format_rt_time(ts):
    """腾讯时间戳 20260804151654 → 2026-08-04 15:16:54"""
    ts = (ts or "").strip()
    if len(ts) >= 14 and ts.isdigit():
        return f"{ts[0:4]}-{ts[4:6]}-{ts[6:8]} {ts[8:10]}:{ts[10:12]}:{ts[12:14]}"
    return ts


def fetch_realtime_batch(codes, batch_size=120):
    """腾讯批量实时行情（一次请求多只股票，超长自动分批）。
    返回 {code: {"code","name","price","prev_close","pct","time"}, ...}，单批失败跳过"""
    if not codes:
        return {}
    out = {}
    for i in range(0, len(codes), batch_size):
        batch = codes[i:i + batch_size]
        symbols = ",".join(code_to_symbol(c) for c in batch)
        try:
            r = _get("https://qt.gtimg.cn/q=" + symbols,
                     headers={**HEADERS, "Referer": "https://gu.qq.com"})
            r.encoding = "gbk"
            for m in re.finditer(r'v_\w+="([^"]*)"', r.text):
                f = m.group(1).split("~")
                if len(f) < 35 or not f[2]:
                    continue
                out[f[2]] = {
                    "code": f[2],
                    "name": f[1],
                    "price": float(f[3]),
                    "prev_close": float(f[4]),
                    "pct": float(f[32]),
                    "time": _format_rt_time(f[30]),
                }
        except Exception:
            continue  # 单批失败跳过，不影响其他批次
    return out


def _decode_unicode_escapes(s):
    """还原 \\uXXXX 转义为真实字符（smartbox 返回的名称可能是转义形式）"""
    return re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), s)


def search_by_name(q, limit=10):
    """按名称/拼音/代码模糊搜索A股（腾讯 smartbox 搜索建议接口）。
    返回 [{"code","name","market"}, ...]，失败返回 []"""
    try:
        r = _get("https://smartbox.gtimg.cn/s3/",
                 params={"v": "2", "q": q, "t": "all"})
        # 自动识别编码：优先 UTF-8，失败退回 GBK
        try:
            text = r.content.decode("utf-8")
        except UnicodeDecodeError:
            text = r.content.decode("gbk", errors="replace")
        text = text.strip()
        if not text.startswith("v_hint="):
            return []
        payload = text.split("=", 1)[1].strip().strip('"')
        results = []
        for item in payload.split("^"):
            parts = item.split("~")
            if len(parts) < 5:
                continue
            market, code, name, _pinyin, typ = parts[0], parts[1], parts[2], parts[3], parts[4]
            if typ.startswith("GP-A") and code.isdigit() and len(code) == 6:
                results.append({"code": code, "name": _decode_unicode_escapes(name), "market": market})
            if len(results) >= limit:
                break
        return results
    except Exception:
        return []


def calc_pct_change(rows):
    """由 (date, open, close, high, low, volume) 序列计算每日涨跌幅，
    返回 (date, open, close, high, low, volume, pct) 序列，首日 pct 为 None。"""
    out = []
    prev_close = None
    for (d, o, c, h, l, v) in rows:
        pct = None
        if prev_close:
            pct = round((c - prev_close) / prev_close * 100, 2)
        out.append((d, o, c, h, l, v, pct))
        prev_close = c
    return out
