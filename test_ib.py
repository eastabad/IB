from ib_async import IB
import asyncio

async def main():
    ib = IB()
    try:
        await ib.connectAsync('127.0.0.1', 4001, clientId=101)
        print('CONNECTED', ib.managedAccounts())
    except Exception as e:
        print('ERROR', str(e))
    finally:
        if ib.isConnected():
            ib.disconnect()

asyncio.run(main())
