from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from typing import Optional, Literal, Dict, Any
from datetime import datetime, time
from zoneinfo import ZoneInfo
from ib_async import IB
import json
import urllib.request

# 固定回调地址（请替换为你的实际地址）
WEBHOOK_URL = "https://www.tdindicator.top/webhook/IB"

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
        urllib.request.urlopen(req, timeout=8)  # nosec - 受控地址
    except Exception:
        pass  # 回调失败不影响主流程

@app.get("/health")
def health():
    return {"ok": True}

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

    ib = IB()
    result: Dict[str, Any] = {}
    try:
        ib.connect(payload.host, payload.port, clientId=payload.client_id)
        contract = Stock(symbol, "SMART", "USD")

        # 先取消未完成挂单
        cancelled = 0
        for tr in ib.openTrades():
            try:
                if getattr(tr.contract, "symbol", None) == symbol and not tr.isDone():
                    ib.cancelOrder(tr.order)
                    cancelled += 1
            except Exception:
                continue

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
                post_webhook(result)
                return result

            order = MarketOrder(action, qty) if parent_type == "MKT" else LimitOrder(action, qty, parent_limit)
            # 仅父单设置 outsideRth，避免 2109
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
            for _ in range(120):  # ~24s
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
            post_webhook(result)
            return result

        # 入场：可选包围单
        if payload.quantity is None:
            raise HTTPException(status_code=400, detail="quantity required for entry")
        action = base_action
        qty = float(payload.quantity)

        # 干跑
        if payload.dryRun:
            result = {
                "planned": True,
                "symbol": symbol,
                "action": action,
                "quantity": qty,
                "parent_order_type": parent_type,
                "parent_limit": parent_limit,
                "takeProfit": (payload.takeProfit.dict() if payload.takeProfit else None),
                "stopLoss": (payload.stopLoss.dict() if payload.stopLoss else None),
                "in_rth": in_rth,
                "open_orders_cancelled": cancelled,
                "time": now_et.isoformat(),
            }
            post_webhook(result)
            return result

        # 父单
        parent = MarketOrder(action, qty) if parent_type == "MKT" else LimitOrder(action, qty, parent_limit)
        if not in_rth and bool(payload.outsideRth):  # 仅父单且仅非 RTH 设置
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
            # 子单不设置 outsideRth；TIF 继承
            if payload.tif:
                try:
                    tp.tif = payload.tif
                except Exception:
                    pass
            tp.ocaGroup = oca_group
            tp.ocaType = 1  # Cancel remaining
            tp.orderId = ib.client.getReqId()
            tp.parentId = parent_id
            tp.transmit = False
            trades.append(ib.placeOrder(contract, tp))
            takeProfitOrderId = tp.orderId

        if sl and sl.stopPrice is not None:
            if (sl.stopType or "STOP") == "STOP_LIMIT" and sl.stopLimitPrice is not None:
                child = StopLimitOrder(opposite, qty, float(sl.stopPrice), float(sl.stopLimitPrice))
            else:
                child = StopOrder(opposite, qty, float(sl.stopPrice))
            if payload.tif:
                try:
                    child.tif = payload.tif
                except Exception:
                    pass
            child.ocaGroup = oca_group
            child.ocaType = 1
            child.orderId = ib.client.getReqId()
            child.parentId = parent_id
            child.transmit = True
            trades.append(ib.placeOrder(contract, child))
            stopLossOrderId = child.orderId

        # 没有子单则单提父单
        if len(trades) == 1:
            parent.transmit = True
            trades = [ib.placeOrder(contract, parent)]

        for _ in range(120):
            if all(t.isDone() for t in trades):
                break
            ib.sleep(0.2)

        result = {
            "mode": "entryBracket",
            "symbol": symbol,
            "parentId": parent_id,
            "takeProfitOrderId": takeProfitOrderId,
            "stopLossOrderId": stopLossOrderId,
            "in_rth": in_rth,
            "parent_order_type": parent_type,
            "parent_limit": parent_limit,
            "open_orders_cancelled": cancelled,
            "time": now_et.isoformat(),
        }
        post_webhook(result)
        return result

    except HTTPException:
        raise
    except Exception as e:
        result = {"error": str(e), "time": datetime.now(ZoneInfo("UTC")).isoformat()}
        post_webhook(result)
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if ib.isConnected():
            ib.disconnect()