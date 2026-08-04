# -*- coding: utf-8 -*-
"""股票建仓记录 + 自选股可视化页面 - Flask 主程序

启动: python app.py  (或双击 start.bat)
访问: http://127.0.0.1:5000
"""
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta

from flask import Flask, jsonify, render_template, request

import db
import stock_api

app = Flask(__name__)
app.json.ensure_ascii = False  # JSON 中文直出
app.config["TEMPLATES_AUTO_RELOAD"] = True  # 修改模板后即时生效（无需重启）
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0  # 页面/静态文件不缓存


def _safe_print(*args, **kwargs):
    """安全打印：兼容 pythonw 后台运行（无控制台时 print 会抛错）"""
    try:
        print(*args, **kwargs)
    except Exception:
        pass


@app.after_request
def _no_cache(resp):
    """禁止浏览器缓存页面，避免改版后仍看到旧页面"""
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return resp


db.init_db()


# ---------- 工具函数 ----------

def _row_to_dict(row):
    return dict(row)


def _get_position(code):
    conn = db.get_conn()
    try:
        row = conn.execute(
            "SELECT * FROM stock_positions WHERE code=?", (code,)).fetchone()
        return _row_to_dict(row) if row else None
    finally:
        conn.close()


def _get_watch(code):
    conn = db.get_conn()
    try:
        row = conn.execute(
            "SELECT * FROM stock_watchlist WHERE code=?", (code,)).fetchone()
        return _row_to_dict(row) if row else None
    finally:
        conn.close()


def _load_history(code, start=None, end=None):
    """读取某股票缓存K线（可限制日期范围），升序。"""
    conn = db.get_conn()
    try:
        sql = "SELECT trade_date, open, close, high, low, volume, pct_change FROM stock_daily_prices WHERE code=?"
        args = [code]
        if start:
            sql += " AND trade_date >= ?"
            args.append(start)
        if end:
            sql += " AND trade_date <= ?"
            args.append(end)
        sql += " ORDER BY trade_date"
        return [dict(r) for r in conn.execute(sql, args).fetchall()]
    finally:
        conn.close()


def _compute_position(pos, asof=None, start=None, end=None):
    """按模式为一条持仓计算行情指标。返回持仓信息 + 行情字段。"""
    p = dict(pos)
    history = _load_history(p["code"])
    if not history:
        p.update({"has_data": False, "latest": None})
        return p

    p["has_data"] = True
    p["latest"] = history[-1]

    cost = p["buy_price"] * p["shares"] + p.get("fee", 0)

    if asof:
        # 历史单日模式：取 <= asof 的最近一根
        rows = [h for h in history if h["trade_date"] <= asof]
        if not rows:
            p.update({"asof_none": True})
            return p
        h = rows[-1]
        p.update({
            "asof_date": h["trade_date"],
            "asof_close": h["close"],
            "asof_pct": h["pct_change"],          # 该日涨跌幅
            "asof_gain": round((h["close"] - p["buy_price"]) / p["buy_price"] * 100, 2),  # 相对建仓收益
            "asof_value": round(h["close"] * p["shares"], 2),
            "asof_profit": round(h["close"] * p["shares"] - cost, 2),
        })
        return p

    if start and end:
        # 区间模式
        rows = [h for h in history if start <= h["trade_date"] <= end]
        if not rows:
            p.update({"range_none": True})
            return p
        first, last = rows[0], rows[-1]
        high = max(h["high"] for h in rows)
        low = min(h["low"] for h in rows)
        p.update({
            "range_start": first["trade_date"],
            "range_end": last["trade_date"],
            "range_start_close": first["close"],
            "range_end_close": last["close"],
            "range_pct": round((last["close"] - first["close"]) / first["close"] * 100, 2),
            "range_high": high,
            "range_low": low,
            "range_amp": round((high - low) / first["close"] * 100, 2),
        })
        return p

    # 最新模式
    h = history[-1]
    # 今日涨跌额（由涨跌幅反推昨收）
    pct = h["pct_change"]
    today_profit = None
    if pct is not None and pct != 0:
        prev_close = h["close"] / (1 + pct / 100)
        today_profit = round((h["close"] - prev_close) * p["shares"], 2)
    p.update({
        "latest_date": h["trade_date"],
        "latest_close": h["close"],
        "latest_pct": pct,
        "gain": round((h["close"] - p["buy_price"]) / p["buy_price"] * 100, 2),
        "value": round(h["close"] * p["shares"], 2),
        "profit": round(h["close"] * p["shares"] - cost, 2),
        "today_profit": today_profit,
        "cost": round(cost, 2),
    })
    return p


def _compute_watch(w, start=None, end=None):
    """为自选股计算行情指标（不计盈亏）。"""
    w = dict(w)
    history = _load_history(w["code"])
    if not history:
        w.update({"has_data": False})
        return w
    w["has_data"] = True
    if start and end:
        rows = [h for h in history if start <= h["trade_date"] <= end]
        if rows:
            first, last = rows[0], rows[-1]
            w.update({
                "range_start": first["trade_date"],
                "range_end": last["trade_date"],
                "range_start_close": first["close"],
                "range_end_close": last["close"],
                "range_pct": round((last["close"] - first["close"]) / first["close"] * 100, 2),
            })
            return w
    h = history[-1]
    w.update({
        "latest_date": h["trade_date"],
        "latest_close": h["close"],
        "latest_pct": h["pct_change"],
    })
    return w


def _all_codes():
    """持仓 + 自选去重的代码集合"""
    conn = db.get_conn()
    try:
        rows = conn.execute(
            "SELECT code FROM stock_positions UNION SELECT code FROM stock_watchlist").fetchall()
        return [r[0] for r in rows]
    finally:
        conn.close()


def _cleanup_prices_if_orphan(code):
    """删除持仓/自选后调用：若该代码已不在任何列表，则清理其K线缓存（孤儿数据）"""
    conn = db.get_conn()
    try:
        pos = conn.execute("SELECT 1 FROM stock_positions WHERE code=?", (code,)).fetchone()
        wat = conn.execute("SELECT 1 FROM stock_watchlist WHERE code=?", (code,)).fetchone()
        if not pos and not wat:
            cur = conn.execute("DELETE FROM stock_daily_prices WHERE code=?", (code,))
            conn.commit()
            return cur.rowcount
    finally:
        conn.close()
    return 0


def _validate_position(payload, partial=False):
    """校验建仓表单，返回 (字段dict, 错误消息)"""
    code = (payload.get("code") or "").strip()
    if not partial and not code:
        return None, "股票代码不能为空"
    if code and not code.isdigit():
        return None, "股票代码须为数字（如 600519）"
    data = {}
    if code:
        data["code"] = code
    if "name" in payload:
        data["name"] = (payload.get("name") or "").strip()
    if "buy_date" in payload:
        data["buy_date"] = (payload.get("buy_date") or "").strip()
    if "buy_price" in payload:
        try:
            data["buy_price"] = float(payload["buy_price"])
        except (TypeError, ValueError):
            return None, "买入价须为数字"
    if "shares" in payload:
        try:
            data["shares"] = int(payload["shares"])
        except (TypeError, ValueError):
            return None, "股数须为整数"
    if "fee" in payload and payload["fee"] not in (None, ""):
        try:
            data["fee"] = float(payload["fee"])
        except (TypeError, ValueError):
            return None, "手续费须为数字"
    if "note" in payload:
        data["note"] = (payload.get("note") or "").strip()
    return data, None


# ---------- 页面 ----------

@app.route("/")
def index():
    return render_template("index.html")


# ---------- 持仓 API ----------

@app.route("/api/positions", methods=["GET"])
def list_positions():
    asof = request.args.get("asof") or None
    start = request.args.get("start") or None
    end = request.args.get("end") or None

    conn = db.get_conn()
    try:
        rows = conn.execute(
            "SELECT * FROM stock_positions ORDER BY buy_date").fetchall()
        positions = [_compute_position(dict(r), asof, start, end) for r in rows]
    finally:
        conn.close()

    # 汇总 + 每只股票的市值占比（最新模式用最新市值，历史单日模式用当日市值）
    summary = {"count": len(positions)}
    if not asof and not (start and end):
        summary["total_value"] = round(sum(p.get("value") or 0 for p in positions), 2)
        summary["total_cost"] = round(sum(p.get("cost") or 0 for p in positions), 2)
        summary["total_profit"] = round(sum(p.get("profit") or 0 for p in positions), 2)
        tps = [p["today_profit"] for p in positions if p.get("today_profit") is not None]
        summary["today_profit"] = round(sum(tps), 2) if tps else None
        total = summary["total_value"]
        for p in positions:
            p["weight"] = round(p["value"] / total * 100, 2) if p.get("value") is not None and total else None
    elif asof:
        total = sum(p.get("asof_value") or 0 for p in positions)
        for p in positions:
            p["weight"] = round(p["asof_value"] / total * 100, 2) if p.get("asof_value") is not None and total else None
    return jsonify({"summary": summary, "positions": positions})


@app.route("/api/positions", methods=["POST"])
def add_position():
    payload = request.get_json(silent=True) or {}
    data, err = _validate_position(payload)
    if err:
        return jsonify({"error": err}), 400
    if _get_position(data["code"]):
        return jsonify({"error": f"股票 {data['code']} 已在持仓中"}), 400
    # 名称补全：没填名称时尝试从实时接口获取
    if not data.get("name"):
        rt = stock_api.fetch_realtime(data["code"])
        data["name"] = rt["name"] if rt else data["code"]
    conn = db.get_conn()
    try:
        conn.execute(
            """INSERT INTO stock_positions (code, name, buy_date, buy_price, shares, fee, note)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (data["code"], data["name"], data.get("buy_date") or date.today().isoformat(),
             data.get("buy_price", 0), data.get("shares", 0),
             data.get("fee", 0), data.get("note", "")))
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True, "code": data["code"]})


@app.route("/api/positions/<code>", methods=["PUT"])
def update_position(code):
    pos = _get_position(code)
    if not pos:
        return jsonify({"error": "持仓不存在"}), 404
    payload = request.get_json(silent=True) or {}
    data, err = _validate_position(payload, partial=True)
    if err:
        return jsonify({"error": err}), 400
    if not data:
        return jsonify({"error": "没有可更新的字段"}), 400
    conn = db.get_conn()
    try:
        sets = ", ".join(f"{k}=?" for k in data)
        conn.execute(f"UPDATE stock_positions SET {sets} WHERE code=?",
                     [*data.values(), code])
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True, "code": code})


@app.route("/api/positions/<code>", methods=["DELETE"])
def delete_position(code):
    conn = db.get_conn()
    try:
        conn.execute("DELETE FROM stock_positions WHERE code=?", (code,))
        conn.commit()
    finally:
        conn.close()
    # 若该代码不再属于任何列表，清理其K线缓存
    cleaned = _cleanup_prices_if_orphan(code)
    return jsonify({"ok": True, "cleaned_kline": cleaned})


# ---------- 自选股 API ----------

@app.route("/api/watchlist", methods=["GET"])
def list_watchlist():
    start = request.args.get("start") or None
    end = request.args.get("end") or None
    conn = db.get_conn()
    try:
        rows = conn.execute("SELECT * FROM stock_watchlist ORDER BY added_date").fetchall()
        items = [_compute_watch(dict(r), start, end) for r in rows]
    finally:
        conn.close()
    return jsonify({"watchlist": items})


@app.route("/api/watchlist", methods=["POST"])
def add_watch():
    payload = request.get_json(silent=True) or {}
    code = (payload.get("code") or "").strip()
    if not code or not code.isdigit():
        return jsonify({"error": "股票代码不能为空且须为数字"}), 400
    if _get_watch(code):
        return jsonify({"error": f"股票 {code} 已在自选股中"}), 400
    name = (payload.get("name") or "").strip()
    note = (payload.get("note") or "").strip()
    if not name:
        rt = stock_api.fetch_realtime(code)
        name = rt["name"] if rt else code
    added_date = (payload.get("added_date") or "").strip() or date.today().isoformat()
    conn = db.get_conn()
    try:
        conn.execute(
            """INSERT INTO stock_watchlist (code, name, added_date, note)
               VALUES (?, ?, ?, ?)""",
            (code, name, added_date, note))
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True, "code": code})


@app.route("/api/watchlist/<code>", methods=["DELETE"])
def delete_watch(code):
    conn = db.get_conn()
    try:
        conn.execute("DELETE FROM stock_watchlist WHERE code=?", (code,))
        conn.commit()
    finally:
        conn.close()
    # 若该代码不再属于任何列表，清理其K线缓存
    cleaned = _cleanup_prices_if_orphan(code)
    return jsonify({"ok": True, "cleaned_kline": cleaned})


# ---------- 行情刷新 / 走势 / 代码查询 ----------

# 大盘指数（刷新行情时一并拉取，用于走势图"大盘走势"叠加）
INDEXES = [("SH000001", "上证指数"), ("399001", "深证成指")]


def _existing_name(code):
    """查询持仓/自选中已有的股票名称；缺失或等于代码时返回 None"""
    conn = db.get_conn()
    try:
        row = conn.execute("SELECT name FROM stock_positions WHERE code=?", (code,)).fetchone()
        if not row:
            row = conn.execute("SELECT name FROM stock_watchlist WHERE code=?", (code,)).fetchone()
        if row and row[0] and row[0] != code:
            return row[0]
    finally:
        conn.close()
    return None


def _refresh_one(code):
    """刷新单只股票的日K线（并发工作单元）。返回该股票的结果字典。"""
    item = {"code": code, "added": 0, "source": None, "error": None, "name": None}
    try:
        rows, source = stock_api.fetch_kline(code)
        if not rows:
            item["error"] = "行情接口均不可用"
            return item
        item["source"] = source
        # 名称补全：大盘用固定名称；已有名称的不再查实时接口（省时）
        idx_name = dict(INDEXES).get(code)
        if idx_name:
            item["name"] = idx_name
        else:
            item["name"] = _existing_name(code)
            if not item["name"]:
                try:
                    rt = stock_api.fetch_realtime(code)
                    item["name"] = rt["name"] if rt else None
                except Exception:
                    pass
        if item["name"] and not (idx_name or _existing_name(code)):
            # 名称刚补全且数据库缺失时，才写入
            conn = db.get_conn()
            try:
                conn.execute(
                    "UPDATE stock_positions SET name=? WHERE code=? AND (name IS NULL OR name='' OR name=code)",
                    (item["name"], code))
                conn.execute(
                    "UPDATE stock_watchlist SET name=? WHERE code=? AND (name IS NULL OR name='' OR name=code)",
                    (item["name"], code))
                conn.commit()
            finally:
                conn.close()
        # 增量：只入库比缓存更新的数据
        max_date = db.get_max_date(code)
        if max_date:
            rows = [r for r in rows if r[0] > max_date]
        if rows:
            item["added"] = len(rows)
            db.upsert_daily_prices(code, stock_api.calc_pct_change(rows))
    except Exception as e:
        item["error"] = str(e)[:100]
    return item


def _refresh_all(concurrency=16):
    """并发刷新全部持仓+自选股 + 大盘指数的日K线（增量），单只失败不中断。
    结果按原代码顺序返回。"""
    codes = _all_codes()
    index_codes = [c for c, _ in INDEXES if c not in codes]
    codes.extend(index_codes)
    if not codes:
        return []

    results = [None] * len(codes)
    with ThreadPoolExecutor(max_workers=concurrency) as ex:
        futures = {ex.submit(_refresh_one, code): i for i, code in enumerate(codes)}
        for fut in as_completed(futures):
            results[futures[fut]] = fut.result()
    return results


def _is_trading_time(now=None):
    """A股交易时段：周一至周五 9:30-11:30、13:00-15:00"""
    if now is None:
        now = datetime.now()
    if now.weekday() >= 5:  # 周六、周日
        return False
    t = now.hour * 60 + now.minute
    return (9 * 60 + 30 <= t <= 11 * 60 + 30) or (13 * 60 <= t <= 15 * 60)


def _refresh_interval(n):
    """按股票数自动计算刷新周期（秒），保持请求量在安全线内（≤100 次/分钟）"""
    if n <= 100:
        return 60      # ≤100 只：每 1 分钟
    if n <= 300:
        return 180     # 100~300：每 3 分钟
    if n <= 500:
        return 300     # 300~500：每 5 分钟
    return 600         # >500：每 10 分钟


def _auto_refresh_loop():
    """后台自动刷新：启动 3 秒后刷新一次（无论时段），之后仅在交易时段按股票数动态周期刷新。"""
    import time
    time.sleep(3)
    try:
        _refresh_all()   # 启动立即刷新一次（保证页面打开即有最新数据）
    except Exception as e:
        _safe_print(f"[自动刷新] 失败: {e}")
    while True:
        # 每次循环按当前股票数重新计算周期（股票增多自动放慢，减少自动加快）
        time.sleep(_refresh_interval(len(_all_codes())))
        if not _is_trading_time():
            continue     # 非交易时段跳过（数据不会变化）
        try:
            _refresh_all()
        except Exception as e:
            _safe_print(f"[自动刷新] 失败: {e}")


@app.route("/api/refresh", methods=["POST"])
def refresh():
    """手动刷新：持仓+自选+大盘，增量拉取日K线。"""
    if not _all_codes():
        return jsonify({"error": "还没有任何持仓或自选股，请先添加"}), 400
    return jsonify({"results": _refresh_all(), "time": date.today().isoformat()})


# 实时行情缓存（5秒内不重复请求腾讯，多人访问共享）
_realtime_lock = threading.Lock()
_realtime_cache = {"ts": 0.0, "data": {}}


@app.route("/api/realtime")
def realtime():
    """批量实时行情（一次请求全部股票），5秒缓存。"""
    import time as _t
    codes = _all_codes()
    if not codes:
        return jsonify({"results": {}})
    now = _t.time()
    with _realtime_lock:
        if now - _realtime_cache["ts"] < 5 and _realtime_cache["data"]:
            return jsonify({"results": _realtime_cache["data"]})
        data = stock_api.fetch_realtime_batch(codes)
        _realtime_cache["ts"] = now
        _realtime_cache["data"] = data
    return jsonify({"results": data})


@app.route("/api/history/<code>")
def history(code):
    start = request.args.get("start") or None
    end = request.args.get("end") or None
    rows = _load_history(code, start, end)
    return jsonify({"code": code, "rows": rows})


@app.route("/api/lookup")
def lookup():
    """按代码查询股票信息（名称/现价/涨跌幅），用于添加时自动补全。"""
    code = (request.args.get("code") or "").strip()
    if not code:
        return jsonify({"error": "缺少 code 参数"}), 400
    try:
        rt = stock_api.fetch_realtime(code)
        if rt:
            return jsonify(rt)
        return jsonify({"error": "未查询到该代码，请检查是否正确"}), 404
    except Exception as e:
        return jsonify({"error": f"查询失败: {str(e)[:80]}"}), 502


@app.route("/api/search")
def search():
    """按名称/拼音/代码模糊搜索A股，用于添加表单的自动补全下拉。"""
    q = (request.args.get("q") or "").strip()
    if not q:
        return jsonify({"results": []})
    if len(q) > 20:
        return jsonify({"results": []})
    return jsonify({"results": stock_api.search_by_name(q)})


if __name__ == "__main__":
    _safe_print("=" * 52)
    print("  股票私人助手（建仓记录 + 自选 + 走势分析）")
    print("  本机访问:   http://127.0.0.1:5000")
    print("  局域网访问: http://<本机IP>:5000  (如 http://192.168.1.242:5000)")
    print("  数据存储: ", db.DB_PATH)
    print("  自动刷新行情：启动立即刷新一次；交易时段(9:30-11:30/13:00-15:00)每 1 分钟一次")
    print("  按 Ctrl+C 停止")
    _safe_print("=" * 52)
    # 后台自动刷新线程（启动即刷新 + 每5分钟），daemon 随主进程退出
    threading.Thread(target=_auto_refresh_loop, daemon=True).start()
    # host=0.0.0.0 监听所有网卡，允许局域网/虚拟网卡 IP 访问
    app.run(host="0.0.0.0", port=5000, debug=False, threaded=True)
