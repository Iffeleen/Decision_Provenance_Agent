# Decision Provenance Agent
## Module 1 — Decision Graph View

**Course:** CSE471 System Analysis and Design  
**Student ID:** 23301455  
**Feature:** Module 1 — Decision Graph View  

---

## What This Module Does

This module displays business decisions and their supporting evidence and assumptions as an **interactive connected graph**. Users can:

- Browse all decisions in a sidebar
- Click a decision to load its relationship graph
- Click any node (decision / evidence / assumption) to view its full details
- See how each piece of evidence supports a decision, and what assumptions it depends on

---

## Technology Stack

| Layer | Technology |
|-------|-----------|
| Language | Python 3.10+ |
| Backend | Flask 3.0 |
| Database | MongoDB (via PyMongo 4.6) |
| Config | python-dotenv |
| CORS | Flask-Cors |
| Frontend | HTML5 / CSS / JavaScript |
| UI Framework | Bootstrap 5.3 |
| Graph Library | vis-network 9.1.6 |

---

## Project Structure

```
Decision-Provenance-Agent/
│
├── backend/
│   ├── app/
│   │   ├── __init__.py        ← Flask app factory, serves frontend
│   │   ├── config.py          ← Loads settings from environment variables
│   │   ├── db.py              ← MongoDB connection helper
│   │   └── routes/
│   │       ├── __init__.py
│   │       └── graph_routes.py ← All API endpoints
│   │
│   ├── run.py                 ← Entry point: starts Flask on port 1455
│   ├── seed.py                ← Inserts sample data into MongoDB
│   ├── requirements.txt       ← Python dependencies
│   └── .env.example           ← Template for environment variables
│
├── frontend/
│   └── index.html             ← Graph UI (served by Flask at /)
│
├── README.md
└── .gitignore
```

---

## Requirements

- Python 3.10 or later
- pip
- A MongoDB instance (MongoDB Atlas free tier recommended, or local MongoDB)
- A web browser

---

## Setup Instructions

### 1. Clone the repository

```bash
git clone <repository-url>
cd Decision-Provenance-Agent
```

### 2. Create a Python virtual environment

```bash
# Windows
python -m venv .venv
.venv\Scripts\activate

# macOS / Linux
python3 -m venv .venv
source .venv/bin/activate
```

### 3. Install Python dependencies

```bash
cd backend
pip install -r requirements.txt
```

### 4. Set up MongoDB

**Option A — MongoDB Atlas (recommended for the team):**

1. Go to [https://www.mongodb.com/atlas](https://www.mongodb.com/atlas) and create a free account.
2. Create a free **M0** cluster.
3. Under **Database Access**, create a database user with read/write access.
4. Under **Network Access**, add your IP address (or `0.0.0.0/0` for development).
5. Click **Connect → Drivers** and copy the connection string.  
   It looks like:  
   `mongodb+srv://username:password@cluster.mongodb.net/?retryWrites=true&w=majority`

**Option B — Local MongoDB:**

Install MongoDB Community Edition and start the service.  
Your connection string will be: `mongodb://localhost:27017/`

### 5. Configure environment variables

```bash
# Inside the backend/ directory
cp .env.example .env
```

Open `.env` and fill in your MongoDB connection string:

```
MONGO_URI=mongodb+srv://your_username:your_password@your_cluster.mongodb.net/?retryWrites=true&w=majority
DB_NAME=decision_provenance
PORT=1455
DEBUG=True
```

> **Never commit `.env` to Git.** It is already listed in `.gitignore`.

### 6. Seed the database with sample data

```bash
# From the backend/ directory, with your virtual environment active:
python seed.py
```

Expected output:
```
Connecting to MongoDB ...
Inserted 3 decisions.
Inserted 8 evidence items.
Inserted 7 assumptions.
Indexes ensured on evidence.decision_id and assumptions.decision_id.

=======================================================
  Seed complete! Database summary:
=======================================================
  Decisions:   3
  Evidence:    8
  Assumptions: 7

  Decision IDs for API testing:
    6756a1b2c3d4e5f678901234  →  Adopt Cloud-Based Inventory System
    6756a1b2c3d4e5f678901235  →  Migrate Customer Database to PostgreSQL
    6756a1b2c3d4e5f678901236  →  Implement Two-Factor Authentication for All Staff
=======================================================
```

> Copy those decision IDs — you will need them for Postman testing.

To re-seed (clear and re-insert):
```bash
python seed.py --force
```

### 7. Start the backend

```bash
# From the backend/ directory:
python run.py
```

You will see:
```
=======================================================
  Decision Provenance Agent — Backend API
=======================================================
  Frontend UI : http://127.0.0.1:1455/
  API root    : http://127.0.0.1:1455/api
  Health      : http://127.0.0.1:1455/api/health
  Debug mode  : True
=======================================================
```

### 8. Open the frontend

Open your browser and go to:  
**[http://127.0.0.1:1455/](http://127.0.0.1:1455/)**

The Flask server serves the frontend automatically.

---

## API Endpoints

### Health Check

```
GET /api/health
```

Returns API and database status.

**Example response (200 OK):**
```json
{
  "status": "ok",
  "message": "Decision Provenance Agent API is running",
  "database": "connected"
}
```

---

### List All Decisions

```
GET /api/decisions
```

Returns a summary list of all decisions (no evidence/assumptions — just the decision fields).

**Example response (200 OK):**
```json
{
  "count": 3,
  "decisions": [
    {
      "_id": "6756a1b2c3d4e5f678901234",
      "title": "Adopt Cloud-Based Inventory System",
      "description": "Replace the current on-premise ...",
      "status": "approved",
      "proposed_by": "Operations Manager",
      "decision_date": "2026-10-15T00:00:00+00:00",
      "created_at": "2026-11-30T10:00:00+00:00"
    }
  ]
}
```

---

### Get a Single Decision

```
GET /api/decisions/<decision_id>
```

Returns the full record for one decision.

**Example:**
```
GET /api/decisions/6756a1b2c3d4e5f678901234
```

**Example response (200 OK):**
```json
{
  "_id": "6756a1b2c3d4e5f678901234",
  "title": "Adopt Cloud-Based Inventory System",
  "description": "Replace the current on-premise ...",
  "purpose": "The existing system suffers from ...",
  "proposed_by": "Operations Manager",
  "decision_date": "2026-10-15T00:00:00+00:00",
  "status": "approved",
  "created_at": "2026-11-30T10:00:00+00:00",
  "updated_at": "2026-11-30T10:00:00+00:00"
}
```

**Error responses:**
- `400` — invalid ID format
- `404` — decision not found

---

### Get Decision Graph ⭐ (Main Feature API)

```
GET /api/decisions/<decision_id>/graph
```

**Purpose:** Fetches the decision plus all linked evidence and assumptions, and returns them as a graph (nodes + edges).

**Headers:** None required

**Parameters:** `decision_id` in the URL path (24-character MongoDB ObjectId hex string)

**Example:**
```
GET /api/decisions/6756a1b2c3d4e5f678901234/graph
```

**Example response (200 OK):**
```json
{
  "decision": {
    "_id": "6756a1b2c3d4e5f678901234",
    "title": "Adopt Cloud-Based Inventory System",
    "status": "approved",
    "proposed_by": "Operations Manager",
    "decision_date": "2026-10-15T00:00:00+00:00"
  },
  "nodes": [
    {
      "id": "6756a1b2c3d4e5f678901234",
      "type": "decision",
      "label": "Adopt Cloud-Based Inventory System",
      "data": { ... }
    },
    {
      "id": "6756a1b2c3d4e5f678901235",
      "type": "evidence",
      "label": "Inventory Error Report Q3 2026",
      "data": { ... }
    },
    {
      "id": "6756a1b2c3d4e5f678901240",
      "type": "assumption",
      "label": "Internet Connectivity Will Remain Reliable at All Sites",
      "data": { ... }
    }
  ],
  "edges": [
    {
      "source": "6756a1b2c3d4e5f678901234",
      "target": "6756a1b2c3d4e5f678901235",
      "relationship": "supported_by"
    },
    {
      "source": "6756a1b2c3d4e5f678901234",
      "target": "6756a1b2c3d4e5f678901240",
      "relationship": "depends_on"
    }
  ]
}
```

**Error responses:**
- `400` — invalid ID format: `{"error": "Invalid ID format. Expected a 24-character hex string."}`
- `404` — not found: `{"error": "Decision not found"}`
- `500` — server error: `{"error": "Failed to build decision graph"}`

---

## Testing with curl

```bash
# Health check
curl http://127.0.0.1:1455/api/health

# List decisions
curl http://127.0.0.1:1455/api/decisions

# Get graph (replace ID with one from seed.py output)
curl http://127.0.0.1:1455/api/decisions/PASTE_ID_HERE/graph

# Test invalid ID (expect 400)
curl http://127.0.0.1:1455/api/decisions/invalid-id/graph

# Test non-existent ID (expect 404)
curl http://127.0.0.1:1455/api/decisions/000000000000000000000000/graph
```

---

## Database Details

- **Database:** `decision_provenance`
- **Collections:**
  - `decisions` — one document per business decision
  - `evidence` — evidence items (linked to a decision via `decision_id`)
  - `assumptions` — assumptions (linked to a decision via `decision_id`)
- **Indexes:** `decision_id` on both `evidence` and `assumptions` for fast graph queries

---

## GitHub Safety

Before pushing:
- `.env` is in `.gitignore` ✓
- No passwords or secrets in any committed file ✓
- `.env.example` has placeholder values only ✓

---

## Future Integration (for teammates)

The database schema is designed so teammates can extend it:

| Feature | How to integrate |
|---------|-----------------|
| Decision Intake Form | POST to `decisions` collection using the same schema |
| Assumption Capture | POST to `assumptions` with `decision_id` FK |
| Evidence Attachments | POST to `evidence` with `decision_id` FK |
| Approval Chain | Add `approvals` collection or embed in `decisions.approvals[]` |
| Meeting Transcripts | Add `meetings` collection, link to `decisions` via `decision_id` |
| Task Management | Add `tasks` collection with `decision_id` FK |

The graph endpoint (`/api/decisions/<id>/graph`) will automatically pick up new evidence and assumptions added by teammates as long as they use the same `decision_id` reference field.
