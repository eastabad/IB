from ib_async import IB
from ib_async.contract import Stock
from ib_async.order import LimitOrder

ib = IB()
try:
    ib.connect('127.0.0.1', 4001, clientId=202)
    contract = Stock('NVDA', 'SMART', 'USD')
    order = LimitOrder('BUY', 1, 174.1)
    order.tif = 'DAY'
    order.outsideRth = True
    trade = ib.placeOrder(contract, order)
    for _ in range(120):  # wait up to ~60s
        if trade.isDone():
            break
        ib.sleep(0.5)
    os = trade.orderStatus
    print({'orderId': trade.order.orderId, 'status': os.status, 'filled': os.filled, 'remaining': os.remaining, 'avgFillPrice': os.avgFillPrice})
except Exception as e:
    print({'error': str(e)})
finally:
    if ib.isConnected():
        ib.disconnect()
