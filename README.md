# trade-bridge

FastAPI bridge for IBKR (ib_async). Endpoints:
- GET /health
- POST /ingest

Systemd:
- deploy/trade-bridge.service

Run (systemd):
- systemctl enable --now trade-bridge

Config:
- Edit app.py `WEBHOOK_URL`
