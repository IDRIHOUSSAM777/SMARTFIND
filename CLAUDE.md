# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project overview

SmartFind is a building-equipment locator + interactive control app.

- **Backend/** — FastAPI + SQLAlchemy on PostgreSQL, Redis for cache / Pub-Sub / heartbeat TTLs, spaCy + rapidfuzz NLP search, sentence-transformers semantic layer, Wake-on-LAN power management.
- **Frontend/** — React 19 + Vite 7 SPA (React Router 7, Bootstrap, axios, recharts), with a global WebSocket-driven `StatusContext` for live status badges.
- **device_agent/** — standalone agent (`agent.py`, port 9000) deployed on each interactive equipment. Receives action dispatch from the backend (print/scan/project/display) and posts results back via callback.
- **edge_node/** — standalone Edge Node service (`python -m edge_node.main`, default port 9001). Owns the heartbeat of objets on its zone (floor), notifies central via `/edge/webhook` on `heartbeat_lost`/`heartbeat_recovered`, and proxies `/execute/{id}/{action}` from central to the device agent. Pure in-memory (no DB, no Redis) — central re-bulk-provisions on restart.

## Commands

Backend (from `Backend/`, inside the `venv/`):
```bash
source venv/bin/activate
uvicorn main:app --reload        # dev server on :8000
pytest tests/                    # run the test suite (only test_search_engine.py at present)
pytest tests/test_search_engine.py::TestNormalizeText::test_basic  # single test
```

Frontend (from `Frontend/`):
```bash
npm run dev      # Vite dev server on :5173
npm run build
npm run lint     # ESLint 9 flat config
npm run preview
```

Device agent (from `device_agent/`):
```bash
DEVICE_AGENT_TOKEN=<same as Backend/.env> python agent.py   # listens on :9000
```

Edge node (from repo root, one process per simulated floor):
```bash
EDGE_NODE_TOKEN=<same as Backend/.env> CENTRAL_URL=http://127.0.0.1:8000 \
  python -m edge_node.main --port 9001 --zone 1
```

Services required locally: PostgreSQL on `127.0.0.1:5432` (DB `smartbuilding_db`; connection string from the required `DATABASE_URL` variable, read by `data/database.py`) and Redis on `localhost:6379` (overridable via `REDIS_HOST`/`REDIS_PORT`/`REDIS_URL`). The Postgres DB must have `pg_trgm` enabled (`CREATE EXTENSION IF NOT EXISTS pg_trgm;`) — `models.Objet` declares a GIN trigram index on `nom_model/type_objet/nom_marque`, and the search engine uses `plainto_tsquery` plus `similarity()` in the trigram fallback.

`Backend/main.py` and `config.py` call `load_dotenv()`, so `Backend/.env` (copied from `Backend/.env.example`) holds all secrets: `DATABASE_URL`, `JWT_SECRET_KEY`, `ADMIN_PASSWORD`, `GEMINI_API_KEY`, `BREVO_API_KEY`, `EMAIL_FROM`, `OTP_PEPPER`, `DEVICE_AGENT_TOKEN`, `BACKEND_PUBLIC_BASE`, `HEARTBEAT_WATCHER_DISABLED`, plus the Edge-layer knobs: `EDGE_NODE_FLOORS` (optional JSON fallback when no `Noeud` row exists), `EDGE_NODE_TOKEN`, `EDGE_NODE_TIMEOUT`, `EDGE_HEALTH_INTERVAL_S`, `EDGE_HEARTBEAT_TIMEOUT_S`, `EDGE_PANNE_AFTER`, `EDGE_ANTI_FLAP_S`, `EDGE_ALERT_DEDUP_MIN`, `EDGE_ORCHESTRATOR_DISABLED`, and (Edge-side only) `CENTRAL_URL`.

Full stack via Docker: `docker-compose up` brings up Postgres, Redis, the FastAPI backend (`:8000`), and the built frontend (`:80`). The compose file injects `DATABASE_URL` / `REDIS_HOST` so the backend image talks to the in-network services.

## Architecture

### Backend startup (`main.py`)
On boot the app:
1. Calls `Base.metadata.create_all()` — there is **no Alembic**; schema lives in `data/models.py`.
2. Runs idempotent additive migrations (`ALTER TABLE … ADD COLUMN IF NOT EXISTS`) for columns added after the original schema: `utilisateurs.vu_par_admin`, `objets.supports_wol/power_state/last_wake_at`, `alertes.vu/status`, `etages.exit_x/exit_y`, `objets.last_used_at`, `noeud_etages.priority` (with backfill: `is_primary=true → 1`, others → `2..n` by `assigned_at`), plus the `noeuds_port_seq` Postgres sequence (starts at 9001, never decremented — ports allocated to deleted Edges are never reused, to avoid collisions with stale DNS/agent caches) and a 2-state Noeud `statut` CHECK constraint (`Active | Panne`) that collapses legacy `Offline/Degraded` rows. **Add new columns the same way** — there is no migration tool, so destructive changes must be applied manually.
3. Seeds two default Noeuds (`Node A` / `Node B`, MAC prefix `52:54:00`, `statut=Panne`, no floor attached) when the `noeuds` table is empty, so the admin lands on a non-empty Edge admin page on first boot.
4. Backfills `vocab_types` / `vocab_marques` from existing `objets` rows (these tables persist the type/marque taxonomy even when the last object of that kind is deleted, so frontend filters stay stable).
5. `_preload_statuts_into_redis()` exists but is **currently commented out** in `startup_event` (`Redis preloading skipped for debug` log). If you need the snapshot consistent with Postgres after a hard restart, re-enable that call.
6. `_catch_up_usage_rollover()` then `usage_rollover_scheduler` — drains any missed monthly rollovers and schedules the next one for the 1st at 00h05 UTC.
7. `_edge_cold_start()` task — populates `orchestrator._DEVICE_LOCATION_REGISTRY` from the DB and bulk-provisions the inventory to every Edge (best effort, non-blocking).
8. `edge_orchestrator.start_background_workers()` — health watcher + failover loop, unless `EDGE_ORCHESTRATOR_DISABLED=1`.
9. `heartbeat_ttl_watcher()` is defined but its `asyncio.create_task(...)` call is **commented out** in `startup_event`. ICMP `ping_devices_background_task` is also kept but unused. Re-enable the heartbeat watcher when you want IoT liveness on objets to fire `raise_or_rearm_alert`.

Routers wired in `main.py` (17 includes, 15 distinct routers): the original `users, objets, search, alertes, iot, public, admin, favoris, realtime, power, actions, chat, stats`, plus the Edge layer `edge, central_api, nodes` (the `nodes` module exposes two: `router` for `/admin/nodes` and `floor_router` for `/admin/floor-attribution`). There is **no `reservations` router and no `Notification` table** — those concepts were removed; equipment liveness flows through alerts and the WebSocket bus instead.

### Auth (`auth.py`)
JWT bearer via `python-jose` + bcrypt. The design has **no `role` column on `Utilisateur`**: regular users are DB rows, and there is exactly **one hardcoded admin** (email `admin@smartfind.com`, password from the `ADMIN_PASSWORD` env var; admin login is disabled when it is unset) that does *not* exist as a DB row. `routers/users.py` `/login` short-circuits on that pair and issues a JWT; `auth.py` synthesizes an in-memory `Utilisateur(id_utilisateur=0, …)` for that JWT subject without touching the DB.

Three dependencies to know:
- `get_current_user` — 401 if missing/invalid; returns the synthetic admin object when the JWT subject is `admin@smartfind.com`.
- `get_current_user_optional` — returns `None` instead of 401; used by `/search` so anonymous users can query.
- `get_current_admin` — gates by `email == "admin@smartfind.com"`, NOT by any role field.

Implications: never add or assume a `role` column on `Utilisateur`; never write `filter_by(role="Admin")`; admin's `id_utilisateur=0` is fake, so any FK that would point to it (e.g. `Alerte.id_utilisateur`, `Favori.id_utilisateur`) must be handled as a special case (see `_ensure_real_user` in `routers/favoris.py`).

Secrets are never hardcoded: `config.require_env` makes `DATABASE_URL`, `JWT_SECRET_KEY` and `OTP_PEPPER` mandatory at import time; `ADMIN_PASSWORD`, `DEVICE_AGENT_TOKEN` and `EDGE_NODE_TOKEN` have no defaults, and token checks fail closed (constant-time compare, empty token = reject). All variables are documented in `Backend/.env.example`.

### User account flow
Signup/login lives in `routers/users.py`. New accounts go through OTP email verification: `generate_otp` produces an 8-digit code, `hash_otp` HMACs it with `OTP_PEPPER` (so a DB leak alone can't replay codes), comparison is constant-time, and emails are sent via Brevo (`sib_api_v3_sdk`). Same flow is reused for password reset (`/forgot-password`). Password reset and login attempts pass through `slowapi` (`data/rate_limit.py`) and `security/anomaly_detection.py` (subnet whitelist, MAC conflict detection, status-flap detection, admin-from-new-IP).

### Search subsystem (`Backend/search/`)
Five collaborating modules — this is the non-obvious part of the codebase:

1. **`nlp_service.NLPParser`** — tokenization, accent/noise normalization, autocorrect via `rapidfuzz`, rule-driven query expansion. Rules in **`search/nlp_rules.json`** (synonyms, status keywords, type aliases, `LANGUAGE_SYNONYMS` for FR/EN/AR/ES). Loads domain vocabulary dynamically from the DB (types, marques, fonctions, salles). `REGEX_IP` / `REGEX_MAC` bypass NLP entirely. `phonetic.py` provides sound-alike matching. `normalize_arabic` collapses Alif/Ya/Ta-marbouta variants and strips tatweel + diacritics; `detect_language` classifies the query as `ar` / `latin` / `mixed`.

2. **`ranking_service.RankingEngine`** — exposes SQL-level scoring columns (`sql_text_rank`, `sql_availability_score`, `sql_popularity_score`, `sql_waiting_score`) plus Python-side helpers (`build_haystack`, `distance_from_user`, `distance_score`). Coarse ranking runs in Postgres, fine-grained bonuses in Python on a small result set. `MATCH_TIER_BONUS` lives here.

3. **`bm25.bm25_scorer`** — canonical Okapi BM25 (`k1=1.5`, `b=0.75`) computed in Python with per-field weights (a hit in `nom_model` outweighs the description). Corpus stats cached in Redis under `bm25:corpus_stats:v2`, invalidated by `clear_search_cache()`. Final BM25 contribution is amplified by `BM25_WEIGHT = 25.0`.

4. **`semantic_service.semantic_service`** — `paraphrase-multilingual-MiniLM-L12-v2` (384-dim, multilingual, CPU-friendly). Embeddings stored as JSON in Redis under `semantic:embeddings:v1` (TTL 1 h, 120 s in-memory freshness). Cosine similarity scaled by `SEMANTIC_WEIGHT = 150.0`.

5. **`search_engine.SmartSearchEngine`** — orchestrates: NLP parse → multilingual translation → autocorrect → expand → SQL with joins + FTS (`@@ plainto_tsquery('simple', ...)`) + ILIKE fallbacks → composite SQL score with `ORDER BY … LIMIT 50/200` → Python re-scoring (tiered bonus `exact=500 > synonym=250 > fuzzy=100 > trigram=40` + BM25 + semantic) → **pg_trgm `similarity()` fallback** when FTS/ILIKE returned zero rows → final sort. Exported as singleton `engine`. Distance sort uses lexicographic key `(floor_diff, distance, -relevance)` so same-floor results always beat farther floors; a soft +25 floor-match bonus is added even without distance sorting.

`search/ping_service.check_ip_active` is a thin async wrapper around the `ping` binary; only used by the legacy ICMP background task — the live system uses the heartbeat TTL watcher instead.

Cache invalidation: any router that mutates `Objet.statut` or inventory must call `data/redis_client.clear_search_cache()`. That wipes `search:*` keys and triggers BM25 corpus-stat + semantic-embedding rebuilds on the next query.

### Realtime + heartbeat protocol
`data/redis_client.py` is the hub for two responsibilities beyond caching:

- **Snapshot keys** — `set_statut_cache(id, statut)` writes `statut:{id_objet}` with a 24 h TTL. Used as the source of truth for instantaneous status reads (the snapshot is hydrated at startup from Postgres).
- **Pub/Sub** — `publish_status_change` and `publish_alert_event` push JSON onto channel `channel:statuts`. `routers/realtime.py` exposes `WS /ws/statuts` which subscribes to that channel via `redis-py` pubsub (run on a thread because `get_message` is blocking) and relays to all connected WebSocket clients. The frontend `StatusContext` connects on mount, snapshots `/objets/statuses`, then updates state per WS message.

The **heartbeat TTL watcher** (`main.heartbeat_ttl_watcher`, runs every 30 s when enabled) walks every `Objet`, reads Redis key `heartbeat:{mac}`, and:
- Key absent + statut ∈ {Disponible, Occupé} → flips to Panne, calls `raise_or_rearm_alert` (anti-doublon, source `IoT`), publishes status change.
- Key absent + statut == Panne → if 5 min since last alert refresh, ré-arme without re-marking unread (avoid badge spam).
- Key present + statut == Panne → auto-recovery: flips to Disponible, calls `auto_resolve_alerts_for_object(source="IoT")`.

**IoT webhooks.** `POST /iot/heartbeat` and `POST /iot/status` require `X-Device-Token` matching `IOT_DEVICE_TOKEN` (`security/device_auth.verify_device_token`, a route dependency that runs before any DB lookup; fails closed when unset). MAC and IP addresses are admin-only in API responses: non-admin search, recommendations and `/objets/{id}` go through `security/redaction.public_objet` / `auth.is_admin`, and the public Thing Description uses `urn:dev:id:{id}`.

`data/alert_service.py` is the single entry point for alert mutations. Every code path that flips an object to a degraded state must go through `raise_or_rearm_alert` to keep the `vu` flag, anti-doublon rules, and Pub/Sub side effects consistent.

### Power management (Wake-on-LAN)
`routers/power.py` exposes endpoints to wake equipment via `wakeonlan.send_magic_packet` to `Objet.mac_adresse`. `auto_wake_if_needed(obj, db)` is called by interactive routers (e.g. `actions`) so a print/scan request implicitly turns the device on if `supports_wol=True`. `Objet.power_state` is one of `on | sleep | unknown`; `last_wake_at` records the most recent wake-up. WoL is the only adapter implemented today, but the API contract is shaped to swap in IPMI / smart-plug / vendor APIs without changing the frontend.

### Edge Nodes architecture (multi-PC failover)
SmartFind ships in two deployment shapes: **mono** (central does everything) and **distributed**, where one or more **Edge Nodes** own the heartbeat of objets on specific floors. The Edge layer is opt-in — with no `Noeud` rows and `EDGE_NODE_FLOORS` empty, every Edge code path is a no-op and the system behaves like the pre-Edge codebase.

**Topology.** `Noeud` (`data/models.py:282`) is the DB-backed Edge registry — it replaces the old `EDGE_NODE_FLOORS` env map as the source of truth (env is still read as a fallback by `orchestrator.reload_config()`). `NoeudEtage` (`data/models.py:325`) is the N-N assignment table between Noeuds and Étages with a `priority` column: **exactly one row with `priority=1` per floor = PRIMARY**, `2..n` are STANDBYs in failover order. `is_primary` is kept for display compat; **source of truth = `priority`**. The pair `(id_noeud, num_etage)` is `UNIQUE`. Noeud `statut` is `Active | Panne` (simplified 2-state model — legacy `Offline/Degraded` rows are auto-migrated at boot).

**Heartbeat & liveness.** A Noeud heartbeats via `/admin/nodes/{id_noeud}/heartbeat` or `/admin/nodes/heartbeat-by-mac/{mac}`. `consecutive_misses ≥ EDGE_PANNE_AFTER` (default 2 ≈ 90 s) flips it to `Panne`. **This is separate from the per-objet `heartbeat:{mac}` Redis-TTL protocol** used by `heartbeat_ttl_watcher` — Noeud liveness lives in Postgres columns, objet liveness lives in Redis keys.

**Background workers** (`data/edge_orchestrator.py`, started from `startup_event` unless `EDGE_ORCHESTRATOR_DISABLED=1`):
- `health_watcher_loop` runs every `EDGE_HEALTH_INTERVAL_S` (15 s): bump misses, detect orphan floors (every assigned Noeud non-Active), promote the best STANDBY via `_score_node_for_floor` (anti-overload + anti-flap + locality scoring — see weights `W_FLOOR_COUNT`, `W_OBJECT_COUNT`, `W_CPU_LOAD`), and emit a dedupe-windowed `Alerte` (`EDGE_ALERT_DEDUP_MIN`, 5 min). Failover takes `SELECT … FOR UPDATE` on the candidate `NoeudEtage` row to prevent two workers double-promoting.
- **Anti-flap.** A Noeud that just came back Active (uptime < `EDGE_ANTI_FLAP_S` ≈ 90 s) does **not** receive new attributions yet.
- **No automatic failback.** When a downed Noeud recovers, its old floors stay where they were reassigned — admin can rebalance manually via the UI. This is deliberate: prevents ping-pong, keeps incident response observable.

**Dispatch (Central → Edge).** `Backend/orchestrator.py` is the aiguilleur. `_DEVICE_LOCATION_REGISTRY` maps `id_objet → num_etage`; per-floor lookup hits the DB for the current `priority=1` Noeud and forwards via `httpx` with `X-Edge-Token`. `populate_registry_from_db` + `bulk_provision_all` run once at boot to announce the inventory to every Edge. **Per-node tokens, not global**: every `Noeud` row has its own `token` column, and the dispatcher uses *that* token per call — not the global `EDGE_NODE_TOKEN` env var (which is only used by `central_api.py` / `edge.py` for cross-instance webhooks).

**Provisioning & notification.** `routers/central_api.py` exposes `/api/devices/add`, `/api/devices/remove/{id}`, `/api/devices/move` and `/api/devices/status` (admin JWT required — no in-repo caller today) plus `/api/edge_notifications/status_change` (called by Edges, gated by `EDGE_NODE_TOKEN`). `routers/edge.py` hosts the Edge-facing endpoints (`/edge/health`, `/edge/registry`, `/edge/devices/status`, `/edge/webhook`), gated by the shared `EDGE_NODE_TOKEN`. Token checks fail closed: an unset token rejects every call.

**Admin surface.** `/admin/nodes` (`pages/AdminNodes.jsx` → `routers/nodes.py`) for Noeud CRUD — port is auto-allocated from `noeuds_port_seq`. `/admin/floor-attribution` (`pages/AdminFloorAttribution.jsx` → `routers/nodes.py` `floor_router`) for managing the priority list per floor.

**Demo IP gotcha.** Switching Wi-Fi networks requires syncing **5** IPs: `Backend/.env`, `Frontend/.env.local`, `noeuds.ip_adress` rows, `objets.ip_adress` rows, and each Edge's `CENTRAL_URL` env. There is no auto-discovery — the dispatcher trusts what's in the DB.

### Interactive device actions (`actions/` + `device_agent/`)
- `actions/catalog.py` — single source of truth for which actions appear on which equipment type. `INTERACTIVE_TYPES` (imprimante, scanner, projecteur, écran intelligent, visioconférence) is the whitelist; `_ACTIONS` declares each action's `input_kind` (none/file/url/text), `accept` MIME types, `max_size`, and what it returns (none/file/session_url). Frontend calls `GET /objets/{id}/actions` to render the right modal.
- `actions/dispatcher.py` — sends a `DeviceTask` to the local agent at `http://{ip}:9000/execute` with `X-Agent-Token`. Visio (`organiser_meeting`) is special-cased: no agent, the URL is generated server-side (`https://meet.jit.si/smartfind-…`). All other actions flow through the agent and either complete synchronously or callback `POST /objets/agent/callback`.
- `device_agent/agent.py` — reference agent (FastAPI on :9000). Has a `SIMULATE` mode (default) and a real-mode that shells out to `lpr`, `simple-scan`, etc.

`DeviceTask` model (`data/models.py`) persists the lifecycle: `pending → dispatched → running → success | failed | timeout`. `payload_path` (uploaded file under `uploads/`), `payload_text`, `result_path`, `result_url`, `error`, `created_at`, `completed_at`.

### Chatbot (`routers/chat.py`)
Thin proxy in front of Gemini (`gemini-2.5-flash` with fallback to `gemini-2.0-flash` and `gemini-flash-latest` on 503). System prompt locks the model to SmartFind navigation/usage Q&A — anything off-topic returns a fixed refusal sentence. Rate-limited via `slowapi`.

### Usage tracking (`data/usage_service.py` + `routers/stats.py`)
Counts per-objet "Occupé" transitions, bucketed by month. Two-tier storage: HOT in Redis (atomic INCR + ZSET for O(log N) top-N) and WARM in Postgres table `usage_stats_monthly` (one row per `(objet, year, month)`, UNIQUE-protected so rollover is idempotent). `record_usage_event(db, id_objet, source)` is the single entry point — every code path that flips an objet to `Occupé` must call it; it also bumps `objets.last_used_at`, which feeds the search popularity score. Errors are swallowed: a stat write must never fail the business operation. `rollover_previous_month(db)` (intended to run on the 1st of each month at 00h05) drains Redis into Postgres. `routers/stats.py` is mounted under `/admin/stats/usage` and exposes `/periods`, `/current`, `/{year}/{month}`, and `/object/{id}/history` for the admin dashboard charts.

### Data model (`data/models.py`)
`Etage` → `Salle` → `Objet`. Many-to-many `Objet ↔ Fonctionnalite` via `association_objet_fonction`. `Utilisateur` has `Historique` (search log) and `Favori` (bookmarked objets). `Alerte` and `DeviceTask` hang off `Objet`. `VocabType` / `VocabMarque` are stand-alone vocab tables. `Noeud` is the Edge registry, `NoeudEtage` is its priority-ordered floor attribution (cf. Edge Nodes section). Statuses on `Objet`: `Disponible`, `Occupé`, `Panne`, `Signalé`. Statuses on `Noeud`: `Active`, `Panne` (2-state model). `Etage.exit_x/exit_y` define the stair/elevator anchor used by the walking-effort distance score. `utilisateurs.vu_par_admin` (added recently) is a boolean for the admin "new user" badge — **not** a role column; auth is still purely by `email == "admin@smartfind.com"`.

### Frontend architecture
`src/App.jsx` is the single router definition, wrapped in `StatusProvider` so any page can read live equipment statuses. Auth is a localStorage `access_token` checked by the `PrivateRoute` wrapper — no context, no refresh flow. All HTTP goes through `src/services/api.js`, an axios instance with a request interceptor that attaches the bearer token; base URL defaults to `http://127.0.0.1:8000` (overridable via `VITE_API_URL`). Pages under `src/pages/` map 1-to-1 with routes; admin pages live under `/admin/*` and reuse the `Admin.jsx` shell for `/dashboard`, `/alerts`, `/add`. i18n is a lightweight custom hook in `i18n.jsx` (not react-i18next). `ChatbotWidget` and `ThemedBackground` are mounted globally; `ErrorBoundary` wraps risky subtrees.

`StatusContext` (`src/contexts/StatusContext.jsx`) opens a WebSocket to `/ws/statuts`, auto-reconnects every 3 s on drop, and maintains `statuses[id_objet]` so any component (`Equipment.jsx`, `Inventory.jsx`, the admin dashboard, search results) can render live badges without polling.

## Conventions

- Code, comments, and log messages are in **French**. Match that style — don't translate existing strings.
- Numerous ad-hoc scripts at the root of `Backend/` (`req_test.py`, `test_db.py`, `test_nlp.py`, `out*.txt`, `*.log`) are developer scratch files. Don't import from them and don't treat them as authoritative. Real tests live under `Backend/tests/`.
- Schema changes: add columns via `Base.metadata.create_all()` (additive) **and** add an idempotent `ALTER TABLE … ADD COLUMN IF NOT EXISTS` migration in `main.py` so existing DBs catch up. Destructive changes require manual SQL.
- Any router that mutates `Objet.statut` must (a) call `clear_search_cache()` and (b) `publish_status_change(...)` so the WS clients update; if it transitions to/from Panne it must go through `raise_or_rearm_alert` / `auto_resolve_alerts_for_object` rather than touching `Alerte` directly.
- Any router that mutates the Edge topology — `Noeud`, `NoeudEtage.priority`, floor attributions — must keep `priority` contiguous (`1..n` per floor) and `is_primary` synced with `priority == 1`. Don't write `Noeud.statut` outside `edge_orchestrator` and `nodes.py`; let the health watcher own that transition so `consecutive_misses` / failover / dedupe stay consistent.
