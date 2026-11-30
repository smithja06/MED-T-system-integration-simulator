# ADR-0012: Local browser security for a loopback engineering tool

**Status:** Accepted (Phase 2.1). Resolves API-01.

**Context.** The Host allow-list stops DNS rebinding but doesn't establish *which page* is calling. A foreign page in the same browser could:
- open the live WebSocket (camera imagery);
- send no-cors POSTs to control routes.

**Decision.**
1. **Loopback-only binding.** `python -m medt_sim` refuses non-loopback hosts (exit code 2). Network exposure needs a separate design with real authentication.
2. **Exact origin allow-list.**
   - `http://127.0.0.1:<port>` and `http://localhost:<port>`.
   - Dev origins only when passed explicitly (`--dev-origin`, `MEDT_SIM_DEV_ORIGINS`).
   - A request with a foreign `Origin` header gets 403 on every route.
   - No CORS headers are ever emitted.
3. **Per-process control token.**
   - Generated with `secrets.token_urlsafe(32)` at startup, kept in memory and never logged.
   - Required (`X-MEDT-Token`) on every POST/PUT/PATCH/DELETE under `/api/`.
   - A missing `Origin` is **not** trusted: the token is still required.
   - The UI obtains it from `GET /api/session-token`, which answers only an allowed Origin, or `Sec-Fetch-Site: same-origin` without a foreign Origin. Cross-origin pages can't read the response (no CORS).
4. **WebSocket `/ws/live`.**
   - With an Origin header, the origin must be allowed; anything else is closed with code 1008 before any data is sent.
   - Without an Origin (a script), the token header is required.
   - Subscriber cap: 4.
5. **Non-browser clients** start the server with `MEDT_SIM_TOKEN` set and send the header, or run the engine in-process (`scripts/benchmark.py`).

**Evidence.**
- `backend/tests/test_api.py` covers foreign HTTP and WebSocket origins, missing or invalid tokens on every control route, token issuance, the dev origin, Host, and non-loopback refusal.
- The Playwright test `a foreign origin cannot control the engine or read live previews` runs a real Chromium page on `http://foreign.test`. It could not read the token, its WebSocket closed with 0 messages, and its no-cors POST did not start the engine.

**Limitations.**
- The design relies on standard browser Origin and `Sec-Fetch-*` behaviour. Only Chromium has been exercised.
- Other local processes running as the same user are out of scope.
- No TLS: loopback only.
