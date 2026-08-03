# -*- coding: utf-8 -*-
"""数据库模块：连接项目目录下 db/Chinook.db（相对路径引用，随项目可迁移）。
管理股票相关的3张表，只新增 stock_ 前缀的表，不碰原有的音乐表。
"""
import os
import sqlite3

# 相对路径：以本文件所在目录为基准，数据库位于 db/Chinook.db
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "db", "Chinook.db")

# 示例建仓数据（价格取腾讯行情接口实测的当日收盘价，真实有效）
SAMPLE_POSITIONS = [
    {"code": "600519", "name": "贵州茅台", "buy_date": "2025-11-17",
     "buy_price": 1419.02, "shares": 100, "fee": 0, "note": "示例：首次刷新行情即可看到效果"},
    {"code": "300750", "name": "宁德时代", "buy_date": "2025-12-10",
     "buy_price": 375.47, "shares": 200, "fee": 0, "note": "示例数据，可删除后录入自己的持仓"},
    {"code": "002594", "name": "比亚迪", "buy_date": "2026-01-06",
     "buy_price": 99.63, "shares": 500, "fee": 0, "note": "示例数据，可删除后录入自己的持仓"},
]

SCHEMA = [
    """
    CREATE TABLE IF NOT EXISTS stock_positions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        code TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL,
        buy_date TEXT NOT NULL,
        buy_price REAL NOT NULL,
        shares INTEGER NOT NULL,
        fee REAL DEFAULT 0,
        note TEXT DEFAULT '',
        created_at TEXT DEFAULT (datetime('now', 'localtime'))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS stock_watchlist (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        code TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL,
        added_date TEXT NOT NULL,
        note TEXT DEFAULT '',
        created_at TEXT DEFAULT (datetime('now', 'localtime'))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS stock_daily_prices (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        code TEXT NOT NULL,
        trade_date TEXT NOT NULL,
        open REAL, close REAL, high REAL, low REAL,
        volume REAL, pct_change REAL,
        UNIQUE(code, trade_date)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_prices_code_date ON stock_daily_prices(code, trade_date)",
]


def get_conn():
    """获取数据库连接。busy_timeout 避免与 DBeaver 同时打开时的锁冲突。"""
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.execute("PRAGMA busy_timeout = 15000")
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    """建表，并在持仓表为空时预置示例数据。"""
    conn = get_conn()
    try:
        for ddl in SCHEMA:
            conn.execute(ddl)
        # 表存在且无数据时，插入示例建仓记录
        count = conn.execute("SELECT COUNT(*) FROM stock_positions").fetchone()[0]
        if count == 0:
            conn.executemany(
                """INSERT INTO stock_positions
                   (code, name, buy_date, buy_price, shares, fee, note)
                   VALUES (:code, :name, :buy_date, :buy_price, :shares, :fee, :note)""",
                SAMPLE_POSITIONS,
            )
        conn.commit()
    finally:
        conn.close()


def upsert_daily_prices(code, rows):
    """批量 upsert 日K线。rows: [(date, open, close, high, low, volume, pct), ...]"""
    conn = get_conn()
    try:
        conn.executemany(
            """INSERT INTO stock_daily_prices
                   (code, trade_date, open, close, high, low, volume, pct_change)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(code, trade_date) DO UPDATE SET
                   open=excluded.open, close=excluded.close, high=excluded.high,
                   low=excluded.low, volume=excluded.volume, pct_change=excluded.pct_change""",
            [(code, d, o, c, h, l, v, p) for (d, o, c, h, l, v, p) in rows],
        )
        conn.commit()
    finally:
        conn.close()


def get_max_date(code):
    """某股票缓存中的最大交易日，无则返回 None"""
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT MAX(trade_date) FROM stock_daily_prices WHERE code=?", (code,)
        ).fetchone()
        return row[0]
    finally:
        conn.close()
