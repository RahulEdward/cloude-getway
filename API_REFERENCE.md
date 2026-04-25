# MT5 Gateway — Full API Reference

Single file reference for every endpoint exposed by the gateway.
Copy-paste this to your AI / backend — it has everything it needs to integrate.

---

## 0. Base configuration

```
BASE_URL : http://144.91.66.211:8080
API_KEY  : dMXkJw9q-hUJdn0NH3GE19nh4iloNSa-l-viojdjzbk

Auth header (required on ALL endpoints except /health):
    X-API-Key: <API_KEY>

Content-Type for POST:
    application/json
```

- Transport is currently **HTTP** (no TLS). Fine for server-to-server testing; switch to Cloudflare Tunnel / Caddy before production.
- One MT5 terminal is spawned **per unique `user_id`**. Keep the id stable for a given trader.
- Every `user_id` must match `^[A-Za-z0-9_\-]+$`, max 64 chars.
- First `/connect` for a new user takes ~10–15 s (template clone + terminal boot + login). Subsequent calls on the same user are instant.
- Reads (account, tick, candles, positions, etc.) and writes (trade, modify, close) **all go through the per-user Redis queue → worker**. The HTTP call blocks until the worker responds or `timeout_s` expires.

### Working demo account for end-to-end tests

```json
{ "login": 105763943, "password": "YOUR_DEMO_PASSWORD", "server": "MetaQuotes-Demo" }
```

### Generic error shape

```
4xx / 5xx  →  { "detail": "<human message>" }
Common codes:
  401  invalid api key
  404  unknown user_id or request_id
  409  no running instance (call /connect first)
  500  template missing / internal
  502  upstream MT5 error (login, order rejection, query failure)
  504  worker didn't respond within timeout_s
```

---

## 1. Lifecycle

### 1.1 `GET /health`  (no auth)

Liveness + Redis + instance count.

```
curl http://144.91.66.211:8080/health
→ { "ok": true, "redis": true, "instances": 1 }
```

---

### 1.2 `POST /connect`

Spawn a portable MT5 terminal for `user_id` and log it in.

**Request body**
```json
{
  "user_id": "trader_42",
  "login": 105763943,
  "password": "YOUR_DEMO_PASSWORD",
  "server": "MetaQuotes-Demo"
}
```

**Response 200**
```json
{ "ok": true, "user_id": "trader_42", "status": "running",
  "terminal_pid": 10992, "worker_pid": 5404 }
```

**Errors** — `401` bad key · `500` template missing · `502` MT5 login failed.

```bash
curl -X POST $BASE/connect -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
  -d '{"user_id":"trader_42","login":105763943,"password":"YOUR_DEMO_PASSWORD","server":"MetaQuotes-Demo"}'
```

---

### 1.3 `POST /disconnect`

Kill the worker + terminal for a user.

**Body** `{ "user_id": "trader_42" }`
**200** `{ "ok": true, "user_id": "trader_42", "status": "stopped" }`
**404** unknown user_id

---

### 1.4 `GET /status/{user_id}`

```json
{
  "user_id": "trader_42",
  "status": "running",                  // created | starting | running | stopped | crashed
  "terminal_pid": 10992,
  "worker_pid": 5404,
  "last_error": null,
  "started_at": 1777038924.98,
  "server": "MetaQuotes-Demo",
  "login": 105763943,
  "last_heartbeat": 1777038946.01,
  "queue_depth": 0
}
```

---

### 1.5 `GET /instances`

Map of all registered users.
```json
{ "trader_42": { "status":"running","terminal_pid":10992,"worker_pid":5404,
                 "login":105763943,"server":"MetaQuotes-Demo","started_at":1777038924.98 } }
```

---

## 2. Account & symbols

### 2.1 `GET /account/{user_id}`

Account state.

**200**
```json
{
  "ok": true,
  "data": {
    "login": 105763943, "name": "Nitin Singh",
    "currency": "USD", "server": "MetaQuotes-Demo",
    "balance": 99997.74, "equity": 99995.07, "profit": -2.67,
    "margin": 60.3, "margin_free": 99934.77, "margin_level": 165829.3,
    "leverage": 100, "trade_allowed": true, "trade_expert": true,
    "limit_orders": 200, "margin_so_mode": 0, "margin_so_call": 50.0,
    "margin_so_so": 30.0, "credit": 0.0, "commission_blocked": 0.0
  }
}
```

---

### 2.2 `GET /symbols/{user_id}`

List symbols. Optional `?group=` filter (MT5 glob, e.g. `*EUR*`, `Forex\\*`).

**200**
```json
{ "ok": true, "count": 27,
  "data": [
    { "name":"EURUSD","description":"Euro vs US Dollar","path":"Forex\\EURUSD",
      "currency_base":"EUR","currency_profit":"USD","digits":5,"spread":2,
      "trade_mode":4,"visible":true,"volume_min":0.01,"volume_max":500,"volume_step":0.01 },
    ...
  ]
}
```

```bash
curl "$BASE/symbols/trader_42?group=*EUR*" -H "X-API-Key: $KEY"
```

---

### 2.3 `GET /symbol/{user_id}/{symbol}`

Full symbol metadata (digits, trade_mode, stops_level, point, tick_size, contract_size, etc.).

```bash
curl "$BASE/symbol/trader_42/EURUSD" -H "X-API-Key: $KEY"
```

---

### 2.4 `GET /tick/{user_id}/{symbol}`

Live bid / ask.

```json
{ "ok": true, "data": {
  "symbol":"EURUSD","time":1777049757,"bid":1.17043,"ask":1.17045,
  "last":0.0,"volume":0,"time_msc":1777049757388,"flags":1030,"volume_real":0.0 } }
```

---

## 3. Historical market data

### 3.1 `GET /candles/{user_id}/{symbol}`

OHLC history.

**Query params**
| param | type | notes |
|---|---|---|
| `timeframe` | string | `M1 M2 M3 M4 M5 M6 M10 M12 M15 M20 M30 H1 H2 H3 H4 H6 H8 H12 D1 W1 MN1` (default `M1`) |
| `count` | int | 1 – 50000 |
| `from` | unix-seconds or ISO-8601 | optional start |
| `to`   | unix-seconds or ISO-8601 | optional end |

**Behaviour**
- only `count` given → latest `count` bars
- `from` + `count` → `count` bars starting from `from`
- `from` + `to`   → every bar in the range

**200**
```json
{ "ok": true, "count": 5, "data": [
  { "time":1777049460,"open":1.17056,"high":1.17058,"low":1.17033,
    "close":1.17044,"tick_volume":92,"spread":1,"real_volume":0 },
  ... ] }
```

```bash
# last 500 M15 bars
curl "$BASE/candles/trader_42/EURUSD?timeframe=M15&count=500" -H "X-API-Key: $KEY"

# date range
curl "$BASE/candles/trader_42/EURUSD?timeframe=H1&from=2026-04-20T00:00:00Z&to=2026-04-24T00:00:00Z" \
     -H "X-API-Key: $KEY"
```

---

### 3.2 `GET /ticks/{user_id}/{symbol}`

Raw tick history.

**Query** `from` (required, ts or ISO), `count` (default 1000, max 100000).

```json
{ "ok":true, "count":1000, "data":[
  { "time":1777049700,"bid":1.17037,"ask":1.17039,"last":0,"volume":0,
    "time_msc":1777049700123,"flags":2,"volume_real":0 }, ... ] }
```

---

## 4. Orders, positions, history

### 4.1 `GET /positions/{user_id}`

Open positions. Optional `?symbol=` filter.

```json
{ "ok":true, "count":8, "data":[
  { "ticket":8359326120,"time":1777048549,"type":0,"volume":0.01,
    "symbol":"EURUSD","price_open":1.17003,"price_current":1.17040,
    "sl":0.0,"tp":0.0,"swap":0.0,"profit":0.37,"magic":534001,
    "comment":"gateway","identifier":8359326120,"reason":3,
    "time_msc":1777048549592,"time_update":1777048549,"external_id":"" }, ... ] }
```

`type`: `0` = BUY, `1` = SELL.

---

### 4.2 `GET /orders/{user_id}`

Pending orders. Optional `?symbol=`.

```json
{ "ok":true, "count":0, "data":[] }
```

---

### 4.3 `GET /history/deals/{user_id}`

Closed deals in a time range.

**Query** `from` (required), `to` (required) — unix seconds or ISO.

```json
{ "ok":true, "count":12, "data":[
  { "ticket":7909183206,"order":8336540453,"time":1776956788,"type":0,
    "entry":0,"volume":0.01,"price":1.16926,"commission":0,"swap":0,"profit":0,
    "symbol":"EURUSD","magic":0,"position_id":8336540453,"comment":"SaaS trade" }, ... ] }
```

---

### 4.4 `GET /history/orders/{user_id}`

Same shape as deals but for order records (including expired / canceled).

---

## 5. Order placement

### 5.1 `POST /trade`

Market order. Goes through the user's queue → serialized execution.

**Body**
```json
{
  "user_id": "trader_42",
  "symbol":  "EURUSD",
  "action":  "BUY",              // or "SELL"
  "lot":     0.01,
  "sl":      0,                  // optional; 0 or null = none
  "tp":      0,                  // optional
  "deviation": 20,               // optional (default 20)
  "magic":   534001,             // optional
  "comment": "strategy_abc",     // optional (max 31 chars)
  "sync":    true,               // default false
  "timeout_s": 15                // used only when sync=true
}
```

**`sync:true`** → HTTP blocks until fill/reject, returns the full result:
```json
{
  "ok": true,
  "request_id": "30365addc4844cfa9d61b0030efd2314",
  "result": {
    "ok": true, "retcode": 10009, "message": "filled",
    "order": 8359890171, "deal": 0, "price": 1.17062, "volume": 0.01,
    "request_id": "30365add...", "raw": { ... full MT5 response ... }
  }
}
```

**`sync:false`** (or omitted) → returns immediately, poll `/result/{request_id}`:
```json
{ "ok": true, "queued": true, "request_id": "30365add..." }
```

`retcode` key values → `10009` = TRADE_RETCODE_DONE (success). Others are MT5 error codes.

---

### 5.2 `GET /result/{request_id}`

Poll an async trade/query result. **404** if not ready (TTL 300 s).
```bash
curl $BASE/result/30365addc4844cfa9d61b0030efd2314 -H "X-API-Key: $KEY"
```

---

### 5.3 `POST /position/modify`

Modify SL / TP of an open position.

**Body**
```json
{ "user_id":"trader_42", "ticket":8359326120,
  "sl":1.16000, "tp":1.18000, "timeout_s":15 }
```

Either `sl` or `tp` is optional — pass the one you want to change. Current value is preserved if omitted.

**200**
```json
{ "ok":true, "data":{ "ok":true, "retcode":10009,
  "comment":"Request executed", "sl":1.16, "tp":1.18 } }
```

---

### 5.4 `POST /position/close`

Close a position fully or partially.

**Body**
```json
{ "user_id":"trader_42", "ticket":8359326120,
  "volume": 0.01,       // optional — partial close if < position.volume
  "deviation": 20,      // optional
  "timeout_s": 15 }
```

**200**
```json
{ "ok":true, "data":{ "ok":true, "retcode":10009, "comment":"close",
  "order":8359872841, "deal":0, "price":0.0, "volume":0.01 } }
```

---

## 6. Typical integration flow

```
1.  POST /connect        (once per user, when they log into your app)
2.  GET  /account/{uid}  (render balance, equity)
3.  GET  /symbols/{uid}  (populate symbol picker — cache this)
4.  GET  /candles/...    (chart)
5.  GET  /tick/...       (live price — poll or refresh on demand)
6.  POST /trade          (user clicks BUY/SELL)
7.  GET  /positions/{uid}(portfolio view, poll every 1–5 s)
8.  POST /position/modify or /position/close
9.  GET  /history/deals  (history/PnL view)
10. POST /disconnect     (on logout)
```

---

## 7. Canonical shell test sequence

```bash
BASE=http://144.91.66.211:8080
KEY=dMXkJw9q-hUJdn0NH3GE19nh4iloNSa-l-viojdjzbk
UID=aitest

curl $BASE/health
curl -X POST $BASE/connect -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
  -d "{\"user_id\":\"$UID\",\"login\":105763943,\"password\":\"YOUR_DEMO_PASSWORD\",\"server\":\"MetaQuotes-Demo\"}"
sleep 12
curl "$BASE/status/$UID"           -H "X-API-Key: $KEY"
curl "$BASE/account/$UID"          -H "X-API-Key: $KEY"
curl "$BASE/symbols/$UID?group=*EUR*" -H "X-API-Key: $KEY"
curl "$BASE/tick/$UID/EURUSD"      -H "X-API-Key: $KEY"
curl "$BASE/candles/$UID/EURUSD?timeframe=M5&count=20" -H "X-API-Key: $KEY"
curl "$BASE/positions/$UID"        -H "X-API-Key: $KEY"
curl -X POST $BASE/trade -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
  -d "{\"user_id\":\"$UID\",\"symbol\":\"EURUSD\",\"action\":\"BUY\",\"lot\":0.01,\"sync\":true}"
curl -X POST $BASE/disconnect -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
  -d "{\"user_id\":\"$UID\"}"
```

---

## 8. Limits & ops notes

- **Concurrency**: ~50 simultaneous users on this VPS (RAM-bound).
- **First /connect** is slow (~10–15 s, template clone + terminal boot + login).
- **Query latency**: tick / account / small candle reads ~30–100 ms. Large symbol lists (`/symbols` unfiltered) can take 1–3 s.
- **Queue serialization**: all ops for one user run one-at-a-time in that user's worker. Two clients hammering the same `user_id` is fine — requests serialize, none are dropped.
- **Result TTL**: async `/trade` and other queued results stay in Redis for 5 minutes. Poll `/result/{request_id}` within that window.
- **Heartbeat**: worker refreshes `last_heartbeat` every `heartbeat_ttl_s/3` seconds. If `last_heartbeat` is older than ~30 s, the worker is stuck / dead.
- **Crash recovery**: if the terminal process dies, supervisor will try to respawn it. If the worker dies, the API marks the user as needing a fresh `/connect` (raw password isn't cached).
