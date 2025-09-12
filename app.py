from fastapi import FastAPI, HTTPException
from fastapi.responses import PlainTextResponse, HTMLResponse
from pydantic import BaseModel, Field
from typing import Optional, Literal, Dict, Any
from datetime import datetime, time
from zoneinfo import ZoneInfo
from ib_async import IB
import json
import urllib.request
import os
import logging
from logging.handlers import RotatingFileHandler

# 固定回调地址（请替换为你的实际地址）
WEBHOOK_URL = "https://www.tdindicator.top/webhook/IB"

LOG_DIR = "/opt/trade-bridge/logs"
LOG_FILE = os.path.join(LOG_DIR, "bridge.log")
os.makedirs(LOG_DIR, exist_ok=True)
_logger = logging.getLogger("bridge")
if not _logger.handlers:
    _logger.setLevel(logging.INFO)
    _h = RotatingFileHandler(LOG_FILE, maxBytes=10 * 1024 * 1024, backupCount=10, encoding="utf-8")
    _h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    _logger.addHandler(_h)


def log_event(event: str, **fields: Any) -> None:
    try:
        _logger.info(json.dumps({"event": event, **fields}, ensure_ascii=False))
    except Exception:
        pass


app = FastAPI(title="IB JSON Bridge")


class Extras(BaseModel):
    referencePrice: Optional[float] = None
    model_config = {"extra": "allow"}


class TakeProfit(BaseModel):
    limitPrice: Optional[float] = None
    model_config = {"extra": "allow"}


class StopLoss(BaseModel):
    stopPrice: Optional[float] = None
    stopType: Optional[Literal["STOP", "STOP_LIMIT"]] = "STOP"
    stopLimitPrice: Optional[float] = None
    model_config = {"extra": "allow"}


class IncomingSignal(BaseModel):
    ticker: str
    action: Literal["buy", "sell"]
    quantity: Optional[float] = Field(default=None, gt=0)
    sentiment: Optional[Literal["flat", "long", "short"]] = None
    extras: Optional[Extras] = None
    takeProfit: Optional[TakeProfit] = None
    stopLoss: Optional[StopLoss] = None
    host: str = "127.0.0.1"
    port: int = 4001
    client_id: int = 1
    tif: Optional[str] = "DAY"
    cancelOpenExisting: Optional[bool] = False
    childTif: Optional[str] = None
    goodTillDate: Optional[str] = None
    outsideRth: Optional[bool] = True
    dryRun: Optional[bool] = False
    model_config = {"extra": "allow"}


def is_us_rth(now_et: Optional[datetime] = None) -> bool:
    tz = ZoneInfo("US/Eastern")
    now = now_et or datetime.now(tz)
    if now.weekday() >= 5:
        return False
    rth_start = time(9, 30)
    rth_end = time(16, 0)
    return rth_start <= now.timetz().replace(tzinfo=None) <= rth_end


def post_webhook(payload: Dict[str, Any]) -> None:
    target = WEBHOOK_URL
    if not target:
        return
    try:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            target,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        urllib.request.urlopen(req, timeout=8)
    except Exception:
        pass


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/logs", response_class=PlainTextResponse)
def logs(lines: int = 300):
    try:
        if not os.path.exists(LOG_FILE):
            return "(no logs)\n"
        with open(LOG_FILE, "r", encoding="utf-8", errors="ignore") as f:
            data = f.read().splitlines()
        tail = data[-max(1, min(lines, 2000)) :]
        return "\n".join(tail) + "\n"
    except Exception as e:
        return f"log read error: {e}\n"


@app.post("/ingest")
def ingest(payload: IncomingSignal):
    from ib_async.contract import Stock
    from ib_async.order import MarketOrder, LimitOrder, StopOrder, StopLimitOrder

    base_action = "BUY" if payload.action.lower() == "buy" else "SELL"
    symbol = payload.ticker

    tz = ZoneInfo("US/Eastern")
    now_et = datetime.now(tz)
    in_rth = is_us_rth(now_et)

    # 父单：RTH 用 MKT；非 RTH 用 LMT(referencePrice)
    parent_type = "MKT"
    parent_limit: Optional[float] = None
    if not in_rth:
        ref = payload.extras.referencePrice if payload.extras else None
        if ref is None:
            raise HTTPException(status_code=400, detail="referencePrice required outside RTH")
        parent_type = "LMT"
        parent_limit = float(ref)

    log_event("ingest_received", payload=payload.model_dump())

    ib = IB()
    result: Dict[str, Any] = {}
    try:
        ib.connect(payload.host, payload.port, clientId=payload.client_id)
        contract = Stock(symbol, "SMART", "USD")

        cancelled = 0
        if bool(payload.cancelOpenExisting):
            for tr in ib.openTrades():
                try:
                    if getattr(tr.contract, "symbol", None) == symbol and not tr.isDone():
                        ib.cancelOrder(tr.order)
                        cancelled += 1
                except Exception:
                    continue
            log_event("cancel_open_orders", symbol=symbol, cancelled=cancelled)

        # 平仓：不挂子单
        is_flat = (payload.sentiment or "").lower() == "flat"
        if is_flat:
            pos = 0.0
            for p in ib.positions():
                try:
                    if getattr(p.contract, "symbol", None) == symbol:
                        pos += float(p.position)
                except Exception:
                    continue
            if pos > 0:
                action = "SELL"
                qty = float(pos)
            elif pos < 0:
                action = "BUY"
                qty = float(abs(pos))
            else:
                result = {
                    "skipped": True,
                    "reason": "no position",
                    "symbol": symbol,
                    "open_orders_cancelled": cancelled,
                }
                log_event("flat_exit_skipped", **result)
                post_webhook(result)
                return result

            order = MarketOrder(action, qty) if parent_type == "MKT" else LimitOrder(action, qty, parent_limit)
            if not in_rth and bool(payload.outsideRth):
                try:
                    order.outsideRth = True
                except Exception:
                    pass
            if payload.tif:
                try:
                    order.tif = payload.tif
                except Exception:
                    pass

            trade = ib.placeOrder(contract, order)
            for _ in range(120):
                if trade.isDone():
                    break
                ib.sleep(0.2)
            os_ = trade.orderStatus
            result = {
                "mode": "flatExit",
                "symbol": symbol,
                "orderId": trade.order.orderId,
                "status": os_.status,
                "filled": os_.filled,
                "avgFillPrice": os_.avgFillPrice,
                "in_rth": in_rth,
                "parent_order_type": parent_type,
                "parent_limit": parent_limit,
                "open_orders_cancelled": cancelled,
                "time": now_et.isoformat(),
            }
            log_event("flat_exit_done", **result)
            post_webhook(result)
            return result

        # 入场：可选包围单
        if payload.quantity is None:
            raise HTTPException(status_code=400, detail="quantity required for entry")
        action = base_action
        qty = float(payload.quantity)

        # 子单 TIF：默认 GTC；若显式 childTif=GTD 且提供 goodTillDate 则用 GTD
        def apply_child_tif(o):
            try:
                if (payload.childTif or "").upper() == "GTD" and payload.goodTillDate:
                    o.tif = "GTD"
                    o.goodTillDate = payload.goodTillDate
                elif payload.childTif:
                    o.tif = payload.childTif
                else:
                    o.tif = "GTC"
            except Exception:
                pass

        # 干跑
        if payload.dryRun:
            plan = {
                "planned": True,
                "symbol": symbol,
                "action": action,
                "quantity": qty,
                "parent_order_type": parent_type,
                "parent_limit": parent_limit,
                "takeProfit": (payload.takeProfit.model_dump() if payload.takeProfit else None),
                "stopLoss": (payload.stopLoss.model_dump() if payload.stopLoss else None),
                "in_rth": in_rth,
                "cancelOpenExisting": bool(payload.cancelOpenExisting),
                "time": now_et.isoformat(),
            }
            log_event("dry_run_result", **plan)
            post_webhook(plan)
            return plan

        # 父单
        parent = MarketOrder(action, qty) if parent_type == "MKT" else LimitOrder(action, qty, parent_limit)
        if not in_rth and bool(payload.outsideRth):
            try:
                parent.outsideRth = True
            except Exception:
                pass
        if payload.tif:
            try:
                parent.tif = payload.tif
            except Exception:
                pass

        opposite = "SELL" if action == "BUY" else "BUY"
        tp_price = payload.takeProfit.limitPrice if payload.takeProfit else None
        sl = payload.stopLoss

        # transmit 链：父单 transmit=False，最后一个子单 transmit=True；子单 OCA 互斥
        parent_id = ib.client.getReqId()
        parent.orderId = parent_id
        parent.transmit = False
        trades = [ib.placeOrder(contract, parent)]

        oca_group = f"OCA-{parent_id}"
        takeProfitOrderId = None
        stopLossOrderId = None

        if tp_price is not None:
            tp = LimitOrder(opposite, qty, float(tp_price))
            apply_child_tif(tp)
            if not in_rth and bool(payload.outsideRth):
                try:
                    tp.outsideRth = True
                except Exception:
                    pass
            tp.ocaGroup = oca_group
            tp.ocaType = 1
            tp.orderId = ib.client.getReqId()
            tp.parentId = parent_id
            tp.transmit = False
            trades.append(ib.placeOrder(contract, tp))
            takeProfitOrderId = tp.orderId

        if sl and sl.stopPrice is not None:
            if not in_rth:
                lim = float(sl.stopLimitPrice if sl.stopLimitPrice is not None else sl.stopPrice)
                child = StopLimitOrder(opposite, qty, float(sl.stopPrice), lim)
            else:
                if (sl.stopType or "STOP") == "STOP_LIMIT" and sl.stopLimitPrice is not None:
                    child = StopLimitOrder(opposite, qty, float(sl.stopPrice), float(sl.stopLimitPrice))
                else:
                    child = StopOrder(opposite, qty, float(sl.stopPrice))
            apply_child_tif(child)
            if not in_rth and bool(payload.outsideRth):
                try:
                    child.outsideRth = True
                except Exception:
                    pass
            child.ocaGroup = oca_group
            child.ocaType = 1
            child.orderId = ib.client.getReqId()
            child.parentId = parent_id
            child.transmit = True
            trades.append(ib.placeOrder(contract, child))
            stopLossOrderId = child.orderId

        if len(trades) == 1:
            parent.transmit = True
            trades = [ib.placeOrder(contract, parent)]

        for _ in range(120):
            if all(t.isDone() for t in trades):
                break
            ib.sleep(0.2)

        summary = {
            "mode": "entryBracket",
            "symbol": symbol,
            "parentId": parent_id,
            "takeProfitOrderId": takeProfitOrderId,
            "stopLossOrderId": stopLossOrderId,
            "ocaGroup": oca_group,
            "in_rth": in_rth,
            "parent_order_type": parent_type,
            "parent_limit": parent_limit,
            "open_orders_cancelled": cancelled,
            "time": now_et.isoformat(),
        }
        log_event("entry_done", **summary)
        post_webhook(summary)
        return summary

    except HTTPException:
        raise
    except Exception as e:
        err = {"error": str(e), "time": datetime.now(ZoneInfo("UTC")).isoformat()}
        log_event("ingest_error", **err)
        post_webhook(err)
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        try:
            if ib.isConnected():
                ib.disconnect()
        except Exception:
            pass
# ========== Trades list UI/API (read-only, from bridge.log) ==========
# ========== Trades list API/UI (read-only from bridge.log) ==========
import re
from typing import List, Tuple

_ASCTIME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3})\\s+\\w+\\s+\\{")

def _read_log_lines(limit_lines: int = 200000) -> List[str]:
    if not os.path.exists(LOG_FILE):
        return []
    try:
        with open(LOG_FILE, "r", encoding="utf-8", errors="ignore") as f:
            lines = f.read().splitlines()
        if limit_lines:
            lines = lines[-int(limit_lines):]
        return lines
    except Exception:
        return []

def _parse_line_to_rec(ln: str) -> Tuple[Optional[str], Optional[dict]]:
    try:
        # 取 JSON 起始位置
        i = ln.find("{")
        if i < 0:
            return None, None
        # 取 asctime（如果有）
        ts = None
        m = _ASCTIME_RE.match(ln)
        if m:
            ts = m.group(1)
        rec = json.loads(ln[i:])
        if ts and "time" not in rec:
            rec["time"] = ts
        return ts, rec
    except Exception:
        return None, None

def _collect_events() -> List[dict]:
    out = []
    for ln in _read_log_lines():
        _, rec = _parse_line_to_rec(ln)
        if not isinstance(rec, dict):
            continue
        ev = rec.get("event")
        if ev in ("ingest_received", "entry_done", "flat_exit_done", "dry_run_result", "ingest_error"):
            out.append(rec)
    return out

def _index_results_with_ingest(symbol: Optional[str] = None) -> List[dict]:
    evs = _collect_events()
    # 先按时间排序（老->新）
    def key_ts(r):
        return r.get("time","")
    evs.sort(key=key_ts)
    # 为每个结果事件匹配最近一次同 symbol 的 ingest_received
    results = []
    last_ingest_for_symbol = {}
    for rec in evs:
        ev = rec.get("event")
        sym = rec.get("symbol") or (rec.get("payload") or {}).get("ticker")
        if ev == "ingest_received":
            last_ingest_for_symbol[sym] = rec
        elif ev in ("entry_done", "flat_exit_done", "dry_run_result"):
            if symbol and (sym or "").upper() != symbol.upper():
                continue
            result = rec.copy()
            result["_matched_ingest"] = last_ingest_for_symbol.get(sym)
            # 构造一个可点击 key（不保证全局唯一，但实用）
            base = sym or ""
            pid = result.get("parentId") or result.get("orderId") or ""
            t = result.get("time") or ""
            result["_key"] = f"{base}|{pid}|{t}"
            results.append(result)
    # 新->老 返回
    results.sort(key=lambda r: r.get("time",""), reverse=True)
    return results

@app.get("/api/trades")
def api_trades(page: int = 1, page_size: int = 50, symbol: Optional[str] = None, mode: Optional[str] = None):
    page = max(1, int(page))
    page_size = max(1, min(int(page_size), 200))
    items = _index_results_with_ingest(symbol=symbol)
    if mode:
        items = [x for x in items if (x.get("mode") == mode)]
    start = (page - 1) * page_size
    paged = items[start:start + page_size] if start < len(items) else []
    # 列表里只返回摘要字段（减小体积）
    def to_row(x):
        return {
            "key": x.get("_key"),
            "time": x.get("time"),
            "symbol": x.get("symbol"),
            "mode": x.get("mode"),
            "parentId": x.get("parentId") or x.get("orderId"),
            "takeProfitOrderId": x.get("takeProfitOrderId"),
            "stopLossOrderId": x.get("stopLossOrderId"),
            "in_rth": x.get("in_rth"),
            "parent_order_type": x.get("parent_order_type"),
            "parent_limit": x.get("parent_limit"),
        }
    return {
        "page": page,
        "page_size": page_size,
        "has_more": len(items) > (start + page_size),
        "items": [to_row(x) for x in paged],
    }

@app.get("/api/trades/detail")
def api_trade_detail(key: str):
    # key 格式: symbol|parentId(or orderId)|time
    parts = key.split("|", 2)
    if len(parts) != 3:
        raise HTTPException(status_code=400, detail="bad key")
    symbol, pid, tm = parts
    # 直接在索引里找该条
    items = _index_results_with_ingest(symbol=symbol or None)
    for x in items:
        if x.get("_key") == key:
            return {
                "ingest": x.get("_matched_ingest", {}).get("payload"),
                "result": x,
            }
    raise HTTPException(status_code=404, detail="not found")

@app.get("/ui/trades", response_class=HTMLResponse)
def ui_trades():
    html_doc = """
<!doctype html>
<meta charset="utf-8">
<title>Trades</title>
<style>
  body { font-family: system-ui, sans-serif; margin: 12px; }
  .grid { display: grid; grid-template-columns: 1.2fr 1.8fr; gap: 14px; }
  .controls { margin-bottom: 10px; display:flex; gap:10px; align-items:center; }
  table { border-collapse: collapse; width: 100%; }
  th, td { border: 1px solid #ddd; padding: 6px 8px; font-size: 13px; }
  th { background: #f4f4f4; text-align: left; position: sticky; top: 0; }
  #list { max-height: 60vh; overflow: auto; }
  textarea { width: 100%; height: 45vh; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 12px; }
  .pane-title { font-weight: 600; margin: 6px 0; }
  button, input, select { padding: 4px 6px; font-size: 13px; }
  .muted { color: #666; }
</style>
<div class="controls">
  <label>Symbol <input id="symbol" size="10" placeholder="e.g. AAPL" /></label>
  <label>Mode
    <select id="mode">
      <option value="">(any)</option>
      <option value="entryBracket">entryBracket</option>
      <option value="flatExit">flatExit</option>
    </select>
  </label>
  <label>Page size
    <select id="ps">
      <option>20</option><option selected>50</option><option>100</option><option>200</option>
    </select>
  </label>
  <button id="btnLoad">Load</button>
  <span id="status" class="muted"></span>
</div>
<div class="grid">
  <div>
    <div id="list">
      <table>
        <thead><tr>
          <th>time</th><th>symbol</th><th>mode</th><th>parentId</th><th>TP</th><th>SL</th>
        </tr></thead>
        <tbody id="tbody"></tbody>
      </table>
    </div>
    <div style="margin-top:8px;display:flex;gap:8px;align-items:center;">
      <button id="prev">Prev</button>
      <span id="pginfo"></span>
      <button id="next">Next</button>
    </div>
  </div>
  <div>
    <div class="pane-title">TradingView 信号原文</div>
    <textarea id="ingest" readonly placeholder="(no data)"></textarea>
    <div class="pane-title">API 返回原文</div>
    <textarea id="result" readonly placeholder="(no data)"></textarea>
  </div>
</div>
<script>
let page=1;
async function load() {
  const symbol = document.getElementById('symbol').value.trim();
  const mode = document.getElementById('mode').value;
  const ps = parseInt(document.getElementById('ps').value,10) || 50;
  const params = new URLSearchParams({page:String(page), page_size:String(ps)});
  if (symbol) params.set('symbol',symbol);
  if (mode) params.set('mode',mode);
  document.getElementById('status').textContent = 'Loading...';
  const r = await fetch('/api/trades?'+params.toString(), {cache:'no-store'});
  const data = await r.json();
  const tb = document.getElementById('tbody');
  tb.innerHTML = '';
  for (const it of data.items) {
    const tr = document.createElement('tr');
    tr.innerHTML = '<td>'+ (it.time||'') +'</td>'
                 + '<td>'+ (it.symbol||'') +'</td>'
                 + '<td>'+ (it.mode||'') +'</td>'
                 + '<td>'+ (it.parentId||'') +'</td>'
                 + '<td>'+ (it.takeProfitOrderId||'') +'</td>'
                 + '<td>'+ (it.stopLossOrderId||'') +'</td>';
    tr.style.cursor = 'pointer';
    tr.onclick = () => showDetail(it.key);
    tb.appendChild(tr);
  }
  document.getElementById('pginfo').textContent = `Page ${data.page} / size ${data.page_size}` + (data.has_more ? ' (more)' : '');
  document.getElementById('prev').disabled = (page<=1);
  document.getElementById('next').disabled = !data.has_more;
  document.getElementById('status').textContent = '';
}
async function showDetail(key) {
  const r = await fetch('/api/trades/detail?key='+encodeURIComponent(key), {cache:'no-store'});
  if (!r.ok) { alert('Not found'); return; }
  const data = await r.json();
  const pretty = v => v ? JSON.stringify(v, null, 2) : '';
  document.getElementById('ingest').value = pretty(data.ingest);
  document.getElementById('result').value = pretty(data.result);
}
document.getElementById('btnLoad').onclick = () => { page=1; load(); };
document.getElementById('prev').onclick = () => { if (page>1) { page--; load(); } };
document.getElementById('next').onclick = () => { page++; load(); };
window.addEventListener('load', load);
</script>
"""
    return HTMLResponse(content=html_doc, status_code=200)