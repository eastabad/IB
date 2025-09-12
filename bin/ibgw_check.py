#!/usr/bin/env python3
import sys, json
from ib_async import IB
from datetime import datetime, timezone

def main():
    if len(sys.argv) < 5:
        print(json.dumps({"ok": False, "error": "usage: ibgw_check.py host port clientId timeout"}))
        return 2
    host = sys.argv[1]
    port = int(sys.argv[2])
    client_id = int(sys.argv[3])
    timeout = float(sys.argv[4])
    ib = IB()
    try:
        ib.connect(host, port, clientId=client_id, timeout=timeout)
        ok = ib.isConnected()
        server_time = None
        try:
            server_time = ib.reqCurrentTime()
        except Exception:
            try:
                ib.reqIds(1)
                server_time = "ok"
            except Exception as e2:
                print(json.dumps({
                    "ok": False,
                    "error": f"connected-but-api-failed: {e2}",
                    "when": datetime.now(timezone.utc).isoformat(),
                }))
                return 3
        print(json.dumps({
            "ok": bool(ok),
            "server_time": str(server_time),
            "when": datetime.now(timezone.utc).isoformat(),
        }))
        return 0 if ok else 4
    except Exception as e:
        print(json.dumps({"ok": False, "error": str(e), "when": datetime.now(timezone.utc).isoformat()}))
        return 5
    finally:
        try:
            if ib.isConnected():
                ib.disconnect()
        except Exception:
            pass

if __name__ == "__main__":
    sys.exit(main())
