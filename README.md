# AI Invoice Automation System

Automated invoice processing: monitors an Outlook mailbox via Microsoft Graph, extracts invoice data with Google Gemini AI, stores structured records in PostgreSQL, and serves a React dashboard for viewing and validation.

## Tech Stack

| Layer | Technology |
|-------|-----------|
| Backend | FastAPI + Uvicorn (Python 3.10+) |
| Email | Microsoft Graph API (Outlook) |
| AI | Google Gemini |
| Database | PostgreSQL |
| Frontend | React + Vite |

## Prerequisites

- Python 3.10+
- Node.js 18+
- PostgreSQL database
- Microsoft Entra app registration (Mail.Read permission) — get `CLIENT_ID`, `CLIENT_SECRET`, `TENANT_ID`
- Google Gemini API key

## Setup

### 1. Clone and create a virtual environment

```bash
git clone <repository-url>
cd Invoice_Automation

python -m venv .venv

# Windows (PowerShell)
.\.venv\Scripts\Activate.ps1

# macOS / Linux
source .venv/bin/activate
```

### 2. Install backend dependencies

```bash
pip install -r requirements.txt
```

### 3. Configure environment variables

```bash
cp .env.example .env
# Edit .env and fill in your credentials
```

See [Environment Variables](#environment-variables) below.

### 4. Install frontend dependencies

```bash
cd invoice-ui
npm install
cd ..
```

## Environment Variables

Create `.env` in the project root (copy from `.env.example`):

```bash
# Microsoft Graph API
MICROSOFT_CLIENT_ID=your_client_id
MICROSOFT_CLIENT_SECRET=your_client_secret
MICROSOFT_TENANT_ID=your_tenant_id
OUTLOOK_MAILBOX=your_mailbox@example.com

# PostgreSQL
POSTGRES_HOST=localhost
POSTGRES_PORT=5432
POSTGRES_DB=your_database
POSTGRES_USER=your_user
POSTGRES_PASSWORD=your_password
POSTGRES_SSLMODE=require        # optional, for cloud Postgres like Neon

# Gemini API
GEMINI_API_KEY=your_gemini_api_key

# Processing (optional, defaults shown)
ENABLE_BACKGROUND_PROCESSING=true
BACKGROUND_PROCESSING_INTERVAL_MINUTES=5
PROCESS_ONLY_NEW_EMAILS=true
MARK_EMAILS_AS_READ=true

# Admin login for the dashboard (optional)
ADMIN_USERNAME=admin
ADMIN_PASSWORD=change_me
SESSION_SECRET_KEY=generate_a_random_string
```

## Running

### Development mode (two servers)

```bash
# Terminal 1 - backend API on http://localhost:8000
python run.py

# Terminal 2 - frontend dev server on http://localhost:5173
cd invoice-ui
npm run dev
```

### Production mode (single server)

```bash
cd invoice-ui
npm run build      # builds into invoice-ui/dist
cd ..

python run.py      # serves API + built UI on http://localhost:8000
```

When `invoice-ui/dist` exists, FastAPI serves the UI automatically — open `http://localhost:8000` in the browser.

## API Endpoints

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/health` | GET | Health check |
| `/api/process` | POST | Trigger a manual processing run |
| `/api/invoices` | GET | List invoices (paginated) |
| `/api/invoices/validation` | GET | List incomplete invoices |
| `/api/sync/status` | GET | Background sync status |
| `/api/sync/stop` | POST | Pause background sync |
| `/api/sync/resume` | POST | Resume background sync |

Interactive docs: `http://localhost:8000/docs`

## How It Works

1. A background task polls the mailbox every `BACKGROUND_PROCESSING_INTERVAL_MINUTES` minutes.
2. New invoice emails are fetched via Microsoft Graph; processed state is tracked in `last_processed.json` / the database.
3. Attachments (PDF, DOCX, XLSX, images) and email body are sent to Gemini for field extraction.
4. Extracted invoices are stored in PostgreSQL; duplicates are skipped.
5. Failed emails stay in the inbox for retry; large PDFs use checkpointed chunk processing.

## Troubleshooting

| Problem | Fix |
|---------|-----|
| `Activate.ps1` blocked | Run `Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned` first, or use `cmd` / Git Bash |
| Blank page on `:8000` | Frontend not built — run `cd invoice-ui && npm run build`, or use dev mode on `:5173` |
| No emails processed | Check `OUTLOOK_MAILBOX`, Graph permissions (Mail.Read), and `last_processed.json` timestamp |
| Gemini errors | Verify `GEMINI_API_KEY` and quota |
| DB connection errors | Check `POSTGRES_*` values; set `POSTGRES_SSLMODE=require` for Neon/cloud DBs |
| Port already in use | `python run.py` uses port 8000 — stop the other process or run uvicorn manually: `.\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8010` |

Logs are written to `logs/` and printed to the console.

## Project Structure

```
Invoice_Automation/
├── app/
│   ├── main.py                  FastAPI app + background processing
│   ├── api/                     API endpoints
│   ├── services/                Graph, Gemini, processor, Postgres services
│   ├── config/settings.py       Env-based configuration
│   └── utils/                   Logging, validation
├── invoice-ui/                  React frontend
├── requirements.txt             Python dependencies
├── run.py                       Dev server entry point
└── .env.example                 Environment template
```
