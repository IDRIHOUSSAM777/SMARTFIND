# SmartFind

**Find, check and use shared equipment in a building — printers, scanners, projectors, screens, cameras — from a single web app.**

SmartFind was built as a final-year project (PFE) at USTHB, Algiers. Users search for equipment in natural language (French, English or Arabic), see where it is on a floor plan, check whether it is available in real time, and send actions to it (print a file, start a scan, open a video meeting). Administrators manage the inventory, follow alerts, and run a distributed layer of per-floor *Edge Nodes* that monitor equipment and take over from each other when one fails.

> Status: academic project, tested locally. It has not been deployed or load-tested in production.

---

## Features

**Search**
- Multilingual natural-language search: `je veux imprimer`, `printer`, `طابعة` and the typo `imprimente` all find a printer.
- Hybrid ranking: PostgreSQL full-text search and `ILIKE` retrieval, Okapi BM25 scoring per field, typo correction (`rapidfuzz`), phonetic matching, synonym expansion from editable rules (`search/nlp_rules.json`), and a `pg_trgm` similarity fallback when nothing matches.
- Optional semantic re-ranking with a multilingual sentence-embedding model (`paraphrase-multilingual-MiniLM-L12-v2`).
- Distance-aware sorting: results on the user's floor come first, then walking distance through the floor's stairs/elevator exit.

**Real-time status**
- Equipment status (`Disponible`, `Occupé`, `Panne`, `Signalé`) pushed to every open browser over WebSocket (Redis Pub/Sub → `WS /ws/statuts`).
- Alerts with de-duplication and auto-resolution when a device comes back.

**Interactive equipment**
- Per-type actions (print, scan, project, display, video meeting) declared in one catalog and dispatched to a small agent running on the device (`device_agent/`), with task tracking and result callbacks.
- Wake-on-LAN to wake sleeping devices before an action.

**Edge Nodes (optional distributed mode)**
- One Edge Node process per floor group monitors device heartbeats and forwards actions.
- The central backend watches node health and promotes a standby node when a primary fails (priority list per floor, anti-flap delay, no automatic failback).

**Accounts and administration**
- Sign-up with email OTP verification (Brevo), password reset, JWT authentication, rate limiting (`slowapi`).
- Admin dashboard: KPIs, user approvals, inventory, alerts, monthly usage statistics, Edge Node and floor-attribution management.
- Security checks: allowed-subnet detection, MAC-conflict detection, status-flap detection, admin login from a new IP.
- In-app assistant (Google Gemini) restricted to questions about using SmartFind.
- Interface in French, English and Arabic.

## Architecture

```
            ┌──────────────────────────┐
 Browser ──▶│ Frontend (React + Vite)  │
            └────────────┬─────────────┘
                REST + WebSocket
            ┌────────────▼─────────────┐      ┌────────────┐
            │ Backend (FastAPI)        │◀────▶│ PostgreSQL │
            │ search · auth · alerts   │      └────────────┘
            │ actions · edge orchestr. │◀────▶┌────────────┐
            └──────┬─────────────┬─────┘      │   Redis    │ cache · Pub/Sub · counters
                   │             │            └────────────┘
          X-Edge-Token     X-Agent-Token
                   │             │
          ┌────────▼───────┐   ┌─▼──────────────┐
          │ edge_node/     │──▶│ device_agent/  │  on each interactive device
          │ (one per floor)│   │ (port 9000)    │
          └────────────────┘   └────────────────┘
```

| Folder | Contents |
|---|---|
| `Backend/` | FastAPI app: `routers/` (HTTP + WebSocket endpoints), `search/` (NLP, BM25, ranking, semantic), `data/` (SQLAlchemy models, Redis, alerts, usage stats, edge orchestrator), `actions/` (device action catalog + dispatcher), `security/` (anomaly detection), `tests/` |
| `Frontend/` | React 19 single-page app (React Router, Bootstrap, axios, Recharts) |
| `edge_node/` | Standalone Edge Node service (FastAPI, in-memory state) |
| `device_agent/` | Reference agent installed on interactive equipment (simulation mode by default) |

## Tech stack

**Backend:** Python, FastAPI, SQLAlchemy 2.0, PostgreSQL (`pg_trgm`, full-text search), Redis, WebSockets, python-jose (JWT), passlib/bcrypt, slowapi, spaCy, RapidFuzz, sentence-transformers (optional), httpx, Brevo API, Google Gemini API, wakeonlan
**Frontend:** React 19, Vite 7, React Router 7, React-Bootstrap, axios, Recharts
**Tooling:** pytest, ESLint, Docker Compose

## Getting started

### Prerequisites
- Python 3.12+ (tested with 3.13)
- Node.js 20+ (tested with 24)
- PostgreSQL 14+ with the `pg_trgm` extension
- Redis 6+

### 1. Database
```bash
createdb smartbuilding_db
psql -d smartbuilding_db -c "CREATE EXTENSION IF NOT EXISTS pg_trgm;"
```
Tables are created automatically when the backend starts.

### 2. Backend
```bash
cd Backend
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
python -m spacy download fr_core_news_sm

cp .env.example .env
# Edit .env: set at least DATABASE_URL, JWT_SECRET_KEY and OTP_PEPPER.
# Generate secrets with: python -c "import secrets; print(secrets.token_urlsafe(48))"

uvicorn main:app --reload        # http://localhost:8000  (API docs: /docs)
```
The backend refuses to start if a required variable is missing. All variables are documented in [`Backend/.env.example`](Backend/.env.example).

Optional semantic search (installs PyTorch, which has no build for Intel Macs on Python 3.13):
```bash
pip install -r requirements-semantic.txt
```
Without it, search works normally and skips the semantic re-ranking step.

### 3. Frontend
```bash
cd Frontend
npm install
cp .env.example .env.local       # optional: VITE_API_URL, defaults to http://<host>:8000
npm run dev                      # http://localhost:5173
```

### 4. Admin account
The built-in admin account is `admin@smartfind.com`. Its password is the `ADMIN_PASSWORD` value in `Backend/.env`; admin login is disabled while it is empty.

### 5. Optional: IoT devices
IoT devices or gateways report heartbeats and status changes to `POST /iot/heartbeat` and `POST /iot/status`. Every call must carry the header `X-Device-Token: <IOT_DEVICE_TOKEN>` (value from `Backend/.env`); without it the backend answers `401`.

### 6. Optional: Edge Nodes and device agents
Both refuse to start without their token, which must match `Backend/.env`.
```bash
# from the repository root, one process per simulated floor
EDGE_NODE_TOKEN=<EDGE_NODE_TOKEN> CENTRAL_URL=http://127.0.0.1:8000 \
  python -m edge_node.main --port 9001 --zone 1

# on an interactive device (simulation mode by default)
cd device_agent && pip install -r requirements.txt
DEVICE_AGENT_TOKEN=<DEVICE_AGENT_TOKEN> python agent.py
```

### Docker Compose
```bash
cp .env.example .env             # sets POSTGRES_PASSWORD for the database container
cp Backend/.env.example Backend/.env   # fill in the secrets
docker compose up -d --build     # frontend :80, backend :8000
```
The Compose setup has not been re-tested since the environment-variable changes in this version. See [`DOCKER_GUIDE.md`](DOCKER_GUIDE.md) (in French).

## Tests

```bash
cd Backend
pytest tests/
```
The suite covers the search pipeline (normalization, multilingual parsing, autocorrect, phonetic matching, BM25, ranking and distance scoring): 293 passing, 12 skipped for an equipment type that was removed from the system.

```bash
cd Frontend
npm run lint
npm run build
```
The frontend build passes. `npm run lint` currently reports existing issues (unused variables, React hooks rules) that are tracked for a follow-up fix.

## Documentation
- [`RAPPORT_MOTEUR_RECHERCHE.md`](RAPPORT_MOTEUR_RECHERCHE.md): design report for the search engine (in French)
- [`DOCKER_GUIDE.md`](DOCKER_GUIDE.md): Docker quick start (in French)
- [`CLAUDE.md`](CLAUDE.md): detailed architecture notes for contributors
- Interactive API reference: `http://localhost:8000/docs` when the backend is running

## Team

SmartFind was developed by a team of four students at USTHB (Université des Sciences et de la Technologie Houari Boumediene, Algiers).

<!-- TEAM-CREDITS: names and GitHub profiles to be confirmed before publishing -->

## License

No license has been chosen yet. Until one is added, all rights are reserved by the authors.
