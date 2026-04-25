# MT5 Gateway

Production-grade multi-user MetaTrader 5 execution gateway. A Windows VPS
service that spawns one MT5 terminal + one Python worker per user, receives
trading signals from a remote SaaS backend over HTTP, and executes orders
through Redis-backed per-user queues.

```
Render backend  ──HTTPS──▶  FastAPI  ──Redis list──▶  per-user worker  ──▶  MT5 terminal
                           (api_server)              (trade_worker)         (portable)
```

## Project layout

```
new-getway/
├── mt5_gateway/
│   ├── api_server.py          # FastAPI endpoints
│   ├── instance_manager.py    # clone template, spawn terminal+worker, supervise
│   ├── mt5_connector.py       # singleton MT5 connection per process
│   ├── trading_engine.py      # BUY/SELL/SL/TP/slippage order logic
│   ├── redis_queue.py         # per-user queue + result pub
│   ├── security.py            # Fernet credential encryption
│   ├── logger.py              # per-user rotating logs
│   ├── config.py              # env-driven settings
│   └── workers/
│       └── trade_worker.py    # one subprocess per user; owns MT5 connection
├── logs/                      # per-user + system logs
├── MT5_INSTANCES/              # created at runtime (user sandboxes)
├── requirements.txt
├── .env.example
├── run_api.bat
└── README.md
```

## Prerequisites

1. **Windows VPS** (Windows Server 2019+ / Windows 10+).
2. **Python 3.11+** on PATH.
3. **Redis** reachable from the VPS (local `redis-server.exe`, Memurai, or a
   managed instance like Upstash/Redis Cloud).
4. A pre-configured **MT5 template folder** (see next section).

## 1. Build the MT5 template (one-time, CRITICAL)

The MT5 Python API cannot toggle AutoTrading — so we ship a template terminal
already configured with AlgoTrading + DLL imports enabled, then clone that
folder per user.

1. Download MT5 from your broker and install it to a standard path.
2. Copy the entire installation directory to `C:\MT5_TEMPLATE\` (it must
   contain `terminal64.exe`, `MQL5\`, `config\`, etc.).
3. Launch `C:\MT5_TEMPLATE\terminal64.exe /portable` once.
4. In the terminal: **Tools → Options → Expert Advisors**:
   - ☑ Allow algorithmic trading
   - ☑ Allow DLL imports
   - ☑ Allow WebRequest (optional)
5. Click the **AutoTrading** button in the toolbar until it is green.
6. File → Exit (clean shutdown so the config is persisted).
7. The template is ready — every user sandbox inherits these settings.

## 2. Install the gateway

```bat
cd C:\Users\Administrator\new-getway
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

## 3. Configure environment

```bat
copy .env.example .env
```

Fill in `.env`:

- `FERNET_KEY` — generate once:
  ```bat
  python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
  ```
- `API_KEYS` — comma-separated list of keys the Render backend will send as
  `X-API-Key`.
- `REDIS_URL` — e.g. `redis://127.0.0.1:6379/0`.
- Paths only need changing if you put the template somewhere other than
  `C:\MT5_TEMPLATE`.

## 4. Run the API

```bat
run_api.bat
```

Or from an activated venv:

```bat
python -m mt5_gateway.api_server
```

Keep this process running (Task Scheduler / NSSM / Windows Service wrapper).
**Run a single Uvicorn worker** — the in-memory instance registry lives in the
API process.

## 5. HTTP API

All endpoints except `/health` require `X-API-Key: <value-from-.env>`.

### `POST /connect`
```json
{
  "user_id": "user_42",
  "login": 12345678,
  "password": "brokerpass",
  "server": "MyBroker-Demo"
}
```
Clones template → spawns terminal → spawns worker → logs in.

### `POST /trade`
```json
{
  "user_id": "user_42",
  "symbol": "EURUSD",
  "action": "BUY",
  "lot": 0.10,
  "sl": 1.0800,
  "tp": 1.0900,
  "sync": false
}
```
By default the signal is queued and the endpoint returns a `request_id`.
Set `"sync": true` (and optional `"timeout_s"`) to wait for the fill result.

### `GET /result/{request_id}`
Fetch a queued trade result (TTL 5 min).

### `GET /status/{user_id}`
Connection status, PIDs, queue depth, last heartbeat.

### `GET /instances`
Full registry snapshot.

### `POST /disconnect`
```json
{ "user_id": "user_42" }
```
Terminates worker and terminal for the given user.

## 6. Operational notes

- **Single API process.** `workers=1` in `api_server.run()` is intentional;
  the `InstanceManager` is in-memory.
- **Per-user isolation.** Every user has their own `C:\MT5_INSTANCES\{user}\`
  folder and their own Python subprocess holding the MT5 connection.
  `MetaTrader5` is a singleton per process — this is the supported way.
- **Crash recovery.** A supervisor loop restarts dead *terminal* processes.
  If the *worker* dies, the password is not cached, so the Render backend
  must re-issue `/connect`. Surface this to your UI.
- **Credentials.** Passwords never touch disk in plaintext. They are
  Fernet-encrypted before being passed to the worker through an env var.
- **Logs.** `logs/{user_id}.log` rotates at 10 MB × 5. System logs are under
  `logs/system_*.log`.
- **Resource planning.** Each running MT5 terminal uses ~250 MB RAM. Size
  the VPS at ~400 MB/user with headroom.
- **Concurrency.** Per-user queue guarantees sequential order execution
  against each account; different users run fully in parallel.

## 7. Smoke test

With the API running and a working template:

```bat
curl -X POST http://localhost:8080/connect ^
  -H "X-API-Key: your-key" ^
  -H "Content-Type: application/json" ^
  -d "{\"user_id\":\"test1\",\"login\":12345678,\"password\":\"xxx\",\"server\":\"MyBroker-Demo\"}"

curl -X POST http://localhost:8080/trade ^
  -H "X-API-Key: your-key" ^
  -H "Content-Type: application/json" ^
  -d "{\"user_id\":\"test1\",\"symbol\":\"EURUSD\",\"action\":\"BUY\",\"lot\":0.01,\"sync\":true}"
```

## 8. Running Redis locally on Windows

If you don't have Redis yet, the quickest option is **Memurai** (Redis-compatible):
<https://www.memurai.com/get-memurai>. Install it as a service; it will listen
on `127.0.0.1:6379` out of the box and match the default `REDIS_URL`.

---

**Stability checklist before going live:**
- [ ] Template has AlgoTrading + DLL imports enabled, persisted cleanly.
- [ ] Broker DEMO login tested end-to-end via `/connect` + `/trade` (sync).
- [ ] API wrapped in NSSM/Task Scheduler so it restarts on crash/reboot.
- [ ] `FERNET_KEY` and `API_KEYS` rotated and stored in the Render secret store.
- [ ] Firewall: only the Render egress IPs can reach `API_PORT`.
