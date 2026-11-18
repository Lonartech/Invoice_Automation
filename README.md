# AI Invoice Automation System

A production-grade automated invoice processing system that monitors an Outlook mailbox, extracts invoice data using AI, and stores structured records in PostgreSQL with a React dashboard for visualization.

## Features

- **Automated Email Processing**: Continuously monitors Outlook mailbox for invoice emails
- **AI-Powered Extraction**: Uses Google Gemini to extract invoice fields from email bodies and attachments (PDF, DOCX, XLSX, images)
- **Parallel Processing**: Processes multiple emails concurrently for optimal performance
- **Duplicate Detection**: Prevents duplicate invoice storage using intelligent deduplication
- **Production-Grade Error Handling**: Retry logic with exponential backoff for API failures
- **Checkpoint System**: Resumable processing for large PDF documents
- **React Dashboard**: Web interface for browsing invoices, validation, and monitoring
- **PostgreSQL Storage**: Reliable database with proper schema and indexing

## Tech Stack

| Layer | Technology |
|-------|-----------|
| Backend API | FastAPI + Uvicorn |
| Email Source | Microsoft Graph API (Outlook) |
| AI Extraction | Google Gemini 3.1 Flash Lite |
| Database | PostgreSQL (Neon) |
| Frontend | React (Vite) |
| Document Processing | PyMuPDF, python-docx, openpyxl |

## Project Structure

```
Invoice_Automation/
├── app/
│   ├── main.py                     FastAPI application & background processing
│   ├── api/                        API endpoints
│   ├── services/
│   │   ├── invoice_processor.py    Email processing orchestration
│   │   ├── gemini_extraction_service.py  AI-based invoice extraction
│   │   ├── graph_service.py        Microsoft Graph API integration
│   │   └── postgres_storage_service.py  Database operations
│   ├── config/settings.py          Configuration management
│   └── utils/                      Validation, logging, utilities
├── invoice-ui/                     React frontend
├── requirements.txt                Python dependencies
├── .env                            Environment configuration
└── logs/                           Application logs
```

## Prerequisites

- Python 3.10+
- Node.js 18+
- PostgreSQL database
- Microsoft Entra app registration with Mail.Read permission
- Google Gemini API key

## Installation

### 1. Clone the repository

```bash
git clone <repository-url>
cd Invoice_Automation
```

### 2. Backend Setup

```bash
# Install Python dependencies
pip install -r requirements.txt

# Configure environment variables
cp .env.example .env
# Edit .env with your credentials
```

### 3. Frontend Setup

```bash
cd invoice-ui
npm install
```

## Configuration

Create a `.env` file in the root directory:

```bash
# Microsoft Graph API
MICROSOFT_CLIENT_ID=your_client_id
MICROSOFT_CLIENT_SECRET=your_client_secret
MICROSOFT_TENANT_ID=your_tenant_id
OUTLOOK_MAILBOX=your_mailbox@example.com

# PostgreSQL
POSTGRES_HOST=your_host
POSTGRES_PORT=5432
POSTGRES_DB=your_database
POSTGRES_USER=your_user
POSTGRES_PASSWORD=your_password
POSTGRES_SSLMODE=require

# Gemini API
GEMINI_API_KEY=your_gemini_api_key

# Processing Settings
ENABLE_BACKGROUND_PROCESSING=true
BACKGROUND_PROCESSING_INTERVAL_MINUTES=5
ENABLE_PARALLEL_EMAIL_PROCESSING=true
MAX_PARALLEL_EMAILS=3
MARK_EMAILS_AS_READ=true
```

## Running the Application

### Development Mode

**Backend:**
```bash
python run.py
```
Runs on `http://localhost:8000`

**Frontend:**
```bash
cd invoice-ui
npm run dev
```
Runs on `http://localhost:5173`

### Production Mode

```bash
# Build frontend
cd invoice-ui
npm run build

# Run backend (serves both API and UI)
python run.py
```

## API Endpoints

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/health` | GET | Health check |
| `/api/process` | POST | Trigger manual processing run |
| `/api/invoices` | GET | List invoices with pagination |
| `/api/invoices/validation` | GET | List incomplete invoices |
| `/api/sync/status` | GET | Sync status and controls |
| `/api/sync/stop` | POST | Pause background sync |
| `/api/sync/resume` | POST | Resume background sync |

Interactive API documentation: `http://localhost:8000/docs`

## Database Schema

### invoices table
- `id` (BIGSERIAL, Primary Key)
- `utr_no` (TEXT)
- `invoice_number` (TEXT)
- `invoice_date` (DATE)
- `invoice_amount` (NUMERIC)
- `total_payment` (NUMERIC)
- `total_net_payment` (NUMERIC)
- `payment_done` (NUMERIC)
- `vendor_name` (TEXT)
- `source` (TEXT)
- `created_at` (TIMESTAMPTZ)

### Additional tables
- `processed_documents` - Document-level deduplication
- `processing_checkpoints` - PDF chunk tracking for large documents
- `email_processing_status` - Email processing state management

## Performance

- **Parallel Processing**: Processes up to 3 emails concurrently (configurable)
- **Typical Performance**: 3 emails with 2 invoices each processed in ~9 seconds
- **Token Usage**: Efficient extraction with minimal token consumption
- **Database**: Optimized with proper indexing for fast queries

## Error Handling

- **Retry Logic**: Automatic retries with exponential backoff for transient failures
- **Checkpoint System**: Resumable processing for large PDFs (>25 pages)
- **Status Tracking**: Failed emails remain in inbox for retry
- **Logging**: Comprehensive logging for monitoring and debugging

## License

[Your License Here]

## Contributing

Contributions are welcome! Please open an issue or submit a pull request.

## Support

For issues and questions, please open an issue on GitHub.
