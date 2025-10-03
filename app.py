import os, datetime as dt
import polars as pl
import psycopg
import requests
from fastapi import FastAPI, Header, HTTPException
api = FastAPI()

QDB_SQL = os.getenv("QDB_SQL_URI")  # z.B. postgresql://ro_user:***@questdb:8812/qdb
QDB_ILP = os.getenv("QDB_ILP_URL")  # z.B. http://questdb:9000/write
SECRET  = os.getenv("WORKER_TOKEN", "change-me")

def rsi(series: pl.Series, period: int = 14) -> pl.Series:
    chg = series.diff()
    gain = chg.clip_min(0).rolling_mean(period)
    loss = (-chg.clip_max(0)).rolling_mean(period)
    rs = gain / loss
    return 100 - (100 / (1 + rs))

def ema(series: pl.Series, span: int) -> pl.Series:
    alpha = 2 / (span + 1); out=[]; prev=None
    for x in series.to_list():
        prev = x if prev is None else alpha*x + (1-alpha)*prev
        out.append(prev)
    return pl.Series(out)

@api.get("/health")
def health(): return {"ok": True}

@api.post("/run")
def run(payload: dict, authorization: str|None = Header(None)):
    if authorization != f"Bearer {SECRET}":
        raise HTTPException(status_code=401, detail="unauthorized")

    symbols = payload.get("symbols", ["AAPL","MSFT","NVDA"])
    lookback = int(payload.get("lookback_days", 200))
    calc_version = payload.get("calc_version", "v1")
    since = (dt.datetime.utcnow() - dt.timedelta(days=lookback)).date().isoformat()
    syms_sql = ",".join([f"'{s}'" for s in symbols])

    sql = f"""
      SELECT symbol, ts, open, high, low, close, volume
      FROM market_data_eod
      WHERE ts >= '{since}' AND symbol IN ({syms_sql})
      ORDER BY symbol, ts
    """
    with psycopg.connect(QDB_SQL) as conn:
        rows = conn.execute(sql).fetchall()

    df = pl.DataFrame(rows, schema={"symbol": pl.Utf8, "ts": pl.Datetime,
                                    "open": pl.Float64, "high": pl.Float64,
                                    "low": pl.Float64, "close": pl.Float64,
                                    "volume": pl.Int64})
    if df.is_empty():
        return {"wrote": 0, "note": "no data"}

    def add_feats(g: pl.DataFrame) -> pl.DataFrame:
        c = g["close"]
        return g.with_columns([
            ema(c, 20).alias("ema20"),
            rsi(c, 14).alias("rsi14"),
            pl.lit(calc_version).alias("calc_version")
        ])
    feat = df.group_by("symbol", maintain_order=True).map_groups(add_feats)

    def to_ns(ts): return int(ts.timestamp() * 1_000_000_000)
    lines=[]
    for r in feat.iter_rows(named=True):
        tsns = to_ns(r["ts"]); sym = r["symbol"]
        if r["ema20"] is not None:
            lines.append(f"indicators_daily,symbol={sym},name=ema,params=20,calc_version={calc_version} value={r['ema20']} {tsns}")
        if r["rsi14"] is not None:
            lines.append(f"indicators_daily,symbol={sym},name=rsi,params=14,calc_version={calc_version} value={r['rsi14']} {tsns}")

    body = ("\n".join(lines)).encode()
    resp = requests.post(QDB_ILP, data=body, headers={"Content-Type":"text/plain"}, timeout=20)
    resp.raise_for_status()
    return {"wrote": len(lines), "symbols": len(symbols), "calc_version": calc_version}