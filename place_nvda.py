from ib_async import IB
from ib_async.contract import Stock
from ib_async.order import LimitOrder
import asyncio

async def main():
    ib = IB()
    try:
        await ib.connectAsync('127.0.0.1', 4001, clientId=201)
        contract = Stock('NVDA', 'SMART', 'USD')
        order = LimitOrder('BUY', 1, 174.1)
        order.tif = 'DAY'
        order.outsideRth = True
        trade = ib.placeOrder(contract, order)
        # wait up to 20s for initial status
        for _ in range(100):
            if trade.isDone():
                break
            await ib.sleep(0.2)
        os = trade.orderStatus
        print({'orderId': trade.order.orderId, 'status': os.status, 'filled': os.filled, 'remaining': os.remaining, 'avgFillPrice': os.avgFillPrice})
    except Exception as e:
        print({'error': str(e)})
    finally:
        if ib.isConnected():
            ib.disconnect()

asyncio.run(main())
