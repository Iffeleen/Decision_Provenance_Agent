# Decision Provenance Agent


---

## Module 1, Feature 2 — Assumption Capture
 

### What This Feature Does

Every decision is built on things we *assume* are true (for example, "market demand will grow by 20%"). This feature lets users:

- Pick a decision and **add the assumptions** behind it
- Record **supporting information** for each assumption
- Set a **review date** to check the assumption again (past dates are not allowed)
- See all assumptions of a decision, **soonest review first**, with a red **Review due** badge when the date has passed
- **Edit** an assumption and mark its status as **Active**, **Validated** (turned out true) or **Invalid** (turned out false)
- **Delete** an assumption

Assumptions are saved in the same `assumptions` collection the graph uses, so they also appear as orange nodes in the **Decision Graph View**.

### Files

| File | Purpose |
|------|---------|
| `backend/app/routes/assumption_routes.py` | All Assumption Capture API endpoints (blueprint, prefix `/api`) |
| `backend/app/__init__.py` | Registers the blueprint and serves the page at `/assumptions` |
| `frontend/assumptions.html` | Assumption Capture page |
| `frontend/index.html` | "Assumption Capture" card on the home page |

### How to Open It

1. Follow the Setup Instructions above (install, `.env`, `python seed.py`, `python run.py`).
2. Open `http://127.0.0.1:1455/login` and sign in.
3. On the home page click **Open Assumptions →**, or go to `http://127.0.0.1:1455/assumptions`.
4. Choose a decision from the dropdown. To create a new decision, click **New decision** (it opens the Intake page).

### Data Model (`assumptions` collection)

| Field | Type | Notes |
|-------|------|-------|
| `_id` | ObjectId | |
| `decision_id` | ObjectId | Links to `decisions._id` |
| `title` | string | The assumption itself (required) |
| `description` | string | Supporting information (optional) |
| `review_date` | date | When to check the assumption again (required) |
| `status` | string | `active`, `validated` or `invalid` |
| `created_at`, `updated_at` | date | Set automatically |

### API Endpoints

#### Add an Assumption

```
POST /api/assumptions
```

**Body (JSON):**
```json
{
  "decision_id": "6756a1b2c3d4e5f678901234",
  "title": "Market demand will grow by 20%",
  "description": "Based on last year's sales report",
  "review_date": "2027-01-31"
}
```

**Response:** `201 Created` with the saved assumption (`status` starts as `active`).

**Errors:**
- `400` — invalid decision ID, empty title, date not in `YYYY-MM-DD` format, or date in the past
- `404` — decision not found

---

#### List a Decision's Assumptions

```
GET /api/decisions/<decision_id>/assumptions
```

**Example response (200 OK):**
```json
{
  "decision": "Adopt Cloud-Based Inventory System",
  "count": 1,
  "assumptions": [
    {
      "_id": "6b12c0e99b998d52f3ee3f65",
      "decision_id": "6756a1b2c3d4e5f678901234",
      "title": "Market demand will grow by 20%",
      "description": "Based on last year's sales report",
      "review_date": "2027-01-31T00:00:00",
      "status": "active",
      "review_due": false
    }
  ]
}
```

`review_due` is `true` when the review date is today or has passed. Results are sorted by review date (soonest first).

**Errors:** `400` invalid ID, `404` decision not found.

---

#### Update an Assumption

```
PUT /api/assumptions/<assumption_id>
```

Send only the fields you want to change: `title`, `description`, `review_date`, `status`.

```json
{ "status": "validated" }
```

**Response:** `200 OK` with the updated assumption.

**Errors:**
- `400` — invalid ID, empty body, empty title, bad date format, or status not one of `active`, `validated`, `invalid`
- `404` — assumption not found

---

#### Delete an Assumption

```
DELETE /api/assumptions/<assumption_id>
```

**Response (200 OK):**
```json
{ "message": "Assumption deleted", "_id": "6b12c0e99b998d52f3ee3f65" }
```

**Errors:** `400` invalid ID, `404` assumption not found.

### Testing with curl

```bash
# Add (replace DECISION_ID with an ID printed by seed.py)
curl -X POST http://127.0.0.1:1455/api/assumptions -H "Content-Type: application/json" -d "{\"decision_id\":\"DECISION_ID\",\"title\":\"Market demand will grow by 20%\",\"review_date\":\"2027-01-31\"}"

# List
curl http://127.0.0.1:1455/api/decisions/DECISION_ID/assumptions

# Update status (replace ASSUMPTION_ID)
curl -X PUT http://127.0.0.1:1455/api/assumptions/ASSUMPTION_ID -H "Content-Type: application/json" -d "{\"status\":\"validated\"}"

# Delete
curl -X DELETE http://127.0.0.1:1455/api/assumptions/ASSUMPTION_ID

# Past date (expect 400)
curl -X POST http://127.0.0.1:1455/api/assumptions -H "Content-Type: application/json" -d "{\"decision_id\":\"DECISION_ID\",\"title\":\"Old\",\"review_date\":\"2020-01-01\"}"
```

### Screenshots

![Assumption Capture page](docs/assumptions-page.png)

## Module 1, Feature 4 — Task Management

### What This Feature Does

A decision is only useful if someone acts on it. This feature lets users:

- Pick a decision and **create tasks** for it with task details, the **assigned person** and a **deadline** (past dates are not allowed)
- See all tasks of a decision, **nearest deadline first**, with a red **Overdue** badge when the deadline has passed and the task is not completed
- **Update the status** of a task: **Pending → In Progress → Completed** (straight from a dropdown on each task)
- Filter tasks by status with chips that show the count of each status
- See each task's **status history** (every change with its time), so we know when work moved forward
- **Edit** or **delete** a task

### Files

| File | Purpose |
|------|---------|
| `backend/app/routes/task_routes.py` | All Task Management API endpoints (blueprint, prefix `/api`) |
| `backend/app/__init__.py` | Registers the blueprint and serves the page at `/tasks` |
| `backend/tests/test_task_routes.py` | Automated tests (in-memory MongoDB via mongomock) |
| `frontend/tasks.html` | Task Management page |
| `frontend/index.html` | "Task Management" card on the home page |

### How to Open It

1. Follow the Setup Instructions above (install, `.env`, `python seed.py`, `python run.py`).
2. Open `http://127.0.0.1:1455/login` and sign in.
3. On the home page click **Open Tasks →**, or go to `http://127.0.0.1:1455/tasks`.
4. Choose a decision from the dropdown, fill in the task form and click **Save task**.

### Data Model (`tasks` collection)

| Field | Type | Notes |
|-------|------|-------|
| `_id` | ObjectId | |
| `decision_id` | ObjectId | Links to `decisions._id` |
| `decision_title` | string | Copy of the decision title (used by reports and alerts) |
| `title` | string | The task (required) |
| `details` | string | Task details (optional) |
| `assigned_to` | string | Person responsible (required) |
| `deadline` | date | Due date (required, not in the past when created) |
| `status` | string | `pending`, `in_progress` or `completed` (starts as `pending`) |
| `status_history` | array | `{from, to, changed_at}` for every status change |
| `created_at`, `updated_at` | date | Set automatically |

### API Endpoints

#### Create a Task

```
POST /api/tasks
```

**Body (JSON):**
```json
{
  "decision_id": "6756a1b2c3d4e5f678901234",
  "title": "Compare prices from three vendors",
  "details": "Collect quotes and share a comparison sheet with finance",
  "assigned_to": "Sifat",
  "deadline": "2026-12-20"
}
```

**Response:** `201 Created` with the saved task (`status` starts as `pending`).

**Errors:**
- `400` — invalid decision ID, empty title or assigned person, deadline not in `YYYY-MM-DD` format, or deadline in the past
- `404` — decision not found

---

#### List a Decision's Tasks

```
GET /api/decisions/<decision_id>/tasks
GET /api/decisions/<decision_id>/tasks?status=pending
```

**Example response (200 OK):**
```json
{
  "decision": "Adopt Cloud-Based Inventory System",
  "count": 1,
  "summary": { "pending": 1, "in_progress": 0, "completed": 0 },
  "tasks": [
    {
      "_id": "6b13272f530ae432db43b7f6",
      "decision_id": "6756a1b2c3d4e5f678901234",
      "decision_title": "Adopt Cloud-Based Inventory System",
      "title": "Compare prices from three vendors",
      "details": "Collect quotes and share a comparison sheet with finance",
      "assigned_to": "Sifat",
      "deadline": "2026-12-20T00:00:00",
      "status": "pending",
      "status_history": [{ "from": null, "to": "pending", "changed_at": "2026-12-05T10:00:00" }],
      "overdue": false
    }
  ]
}
```

`overdue` is `true` when the deadline has passed and the task is not completed. `summary` always counts all statuses, even when `?status=` filters the list.

**Errors:** `400` invalid ID or unknown status filter, `404` decision not found.

---

#### Update a Task's Status

```
PATCH /api/tasks/<task_id>/status
```

```json
{ "status": "in_progress" }
```

**Response:** `200 OK` with the updated task; the change is added to `status_history`.

**Errors:** `400` invalid ID or status not one of `pending`, `in_progress`, `completed` · `404` task not found · `409` task already has that status

---

#### Edit a Task

```
PUT /api/tasks/<task_id>
```

Send only the fields you want to change: `title`, `details`, `assigned_to`, `deadline`.

**Response:** `200 OK` with the updated task. **Errors:** `400` empty body, empty title/assigned person, bad date format · `404` task not found

---

#### Delete a Task

```
DELETE /api/tasks/<task_id>
```

**Response (200 OK):**
```json
{ "message": "Task deleted", "_id": "6b13272f530ae432db43b7f6" }
```

**Errors:** `400` invalid ID, `404` task not found.

### Testing with curl

```bash
# Create (replace DECISION_ID with an ID printed by seed.py)
curl -X POST http://127.0.0.1:1455/api/tasks -H "Content-Type: application/json" -d "{\"decision_id\":\"DECISION_ID\",\"title\":\"Compare vendor prices\",\"assigned_to\":\"Sifat\",\"deadline\":\"2027-01-31\"}"

# List (all, then only pending)
curl http://127.0.0.1:1455/api/decisions/DECISION_ID/tasks
curl "http://127.0.0.1:1455/api/decisions/DECISION_ID/tasks?status=pending"

# Change status (replace TASK_ID)
curl -X PATCH http://127.0.0.1:1455/api/tasks/TASK_ID/status -H "Content-Type: application/json" -d "{\"status\":\"in_progress\"}"

# Edit
curl -X PUT http://127.0.0.1:1455/api/tasks/TASK_ID -H "Content-Type: application/json" -d "{\"assigned_to\":\"Pritam\"}"

# Delete
curl -X DELETE http://127.0.0.1:1455/api/tasks/TASK_ID
```

### Automated Tests

```bash
# From backend/
pip install mongomock
python -m unittest tests/test_task_routes.py
```

## Module 2 — Decision Review and Assumption Monitoring (Sifat)

### What This Feature Does

- Users add **assumptions** (using the existing `POST /api/assumptions`) and **risks** (new: likelihood, impact, owner) to a decision, each with a **review date**.
- Users **record a review** with new evidence. The verdict changes the item's status:
  - assumption: `supports` → validated, `weakens` → active (keep watching), `contradicts` → invalid
  - risk: `still_open` → open, `mitigated` → mitigated, `occurred` → occurred
- A **monitoring board** shows every assumption and risk with its review state (overdue, due today, due soon, scheduled, closed), its review history, and a risk score (likelihood × impact, from 1 to 9).
- Every change is written to the shared activity log, so it appears in the Timeline.

**Page:** `http://localhost:1455/review`  ·  **Files:** `backend/app/routes/review_routes.py`, `frontend/review.html`  ·  **Collections:** `risks`, `reviews`

| Method | Endpoint | What it does |
|---|---|---|
| POST | `/api/risks` | Add a risk: `decision_id`, `title`, `likelihood`, `impact`, `review_date`, optional `description`, `owner` |
| GET | `/api/decisions/<id>/risks` | Risks of a decision |
| PUT | `/api/risks/<id>` | Edit a risk |
| DELETE | `/api/risks/<id>` | Delete a risk and its reviews |
| POST | `/api/reviews` | Record a review: `item_type` (assumption/risk), `item_id`, `verdict`, `note`, optional `evidence`, `next_review_date` |
| GET | `/api/decisions/<id>/monitoring` | Monitoring board: all assumptions and risks with review history and a summary |

## Module 3 — Deadline and Stakeholder Alerts (Sifat)

### What This Feature Does

- The system checks **task deadlines** and **assumption/risk review dates**, and creates a notification when one is overdue, due today, or due within `ALERT_DAYS_AHEAD` days (default 3).
- Who gets it: the person the task is assigned to (or the risk owner), if they have an account, and the decision's proposer (the stakeholder). The same alert is never created twice.
- Notifications show on the **Alerts** page and as a **bell with an unread count** on the Home page.
- With `ALERT_EMAILS=on` and SMTP settings in `.env`, each person also gets **one email** listing their new alerts (Python `smtplib`; Gmail works with an App Password).
- How it runs automatically: with `ALERT_SCHEDULER=on` a background job (APScheduler) checks every `ALERT_CHECK_MINUTES`. Also, opening the alerts runs a check if the last one is more than 10 minutes old.

**Page:** `http://localhost:1455/alerts`  ·  **Files:** `backend/app/alerts.py`, `backend/app/routes/alert_routes.py`, `frontend/alerts.html`  ·  **Collections:** `notifications`, `alert_runs`

| Method | Endpoint | What it does |
|---|---|---|
| GET | `/api/notifications` | My notifications (`?unread=1` for unread only) |
| PATCH | `/api/notifications/<id>/read` | Mark one as read |
| POST | `/api/notifications/read-all` | Mark all mine as read |
| POST | `/api/alerts/run` | Run the deadline check now |
| GET | `/api/alerts/status` | Last check time and settings |

## Module 4 — Follow-Up Activity Log (Sifat)

- A table of every change made to **tasks** and **review items** (assumptions, risks, reviews): what changed (from → to), when, and by whom. Filter by everything / tasks / review items.
- **Download as PDF** (ReportLab).
- It reads the shared `activity_logs` collection, and adds task status changes from each task's `status_history` that happened before the activity log existed.

**Page:** `http://localhost:1455/followup`  ·  **Files:** `backend/app/routes/followup_routes.py`, `backend/app/pdf_reports.py`, `frontend/followup.html`

| Method | Endpoint | What it does |
|---|---|---|
| GET | `/api/decisions/<id>/followup-log?scope=all\|tasks\|reviews` | The log as JSON |
| GET | `/api/decisions/<id>/followup-log.pdf?scope=...` | The log as a PDF download |

### Automated Tests (Modules 2–4)

```bash
cd backend
python -m unittest tests/test_sifat_modules.py
```

Uses an in-memory fake MongoDB (mongomock). Email is replaced with a fake, so no API key or internet is needed.

---

## Module 1, Feature 3 — Decision Graph View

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
