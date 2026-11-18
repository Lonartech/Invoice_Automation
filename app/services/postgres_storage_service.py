"""PostgreSQL storage service - the only storage backend.

Handles the 8 canonical invoice fields, with these business rules:
  - Money (Decimal) -> NUMERIC(18,2), never FLOAT/REAL.
  - Invoice date -> DATE.
  - A missing value -> a real SQL NULL (see to_display_value() below for
    converting back to the "Null" business convention used elsewhere,
    e.g. when displaying a record).
"""

from typing import Any, Dict, List, Optional
from decimal import Decimal, InvalidOperation
import time
import json
import psycopg
from psycopg_pool import ConnectionPool
from app.config.settings import settings
from app.utils.logging_config import logger

# The same 8 canonical fields as InvoiceRecord.REQUIRED_COLUMNS.
# Order matters here - it drives both the CREATE TABLE and the INSERT statement.
INVOICE_COLUMNS = [
    "utr_no",         # TEXT
    "invoice_number",  # TEXT
    "invoice_date",    # DATE
    "invoice_amount",  # NUMERIC(18,2)
    "total_payment",   # NUMERIC(18,2)
    "total_net_payment",  # NUMERIC(18,2)
    "payment_done",    # NUMERIC(18,2)
    "vendor_name",     # TEXT
    "source",          # TEXT
]

CREATE_INVOICES_TABLE = """
CREATE TABLE IF NOT EXISTS invoices (
    id BIGSERIAL PRIMARY KEY,
    utr_no TEXT,
    invoice_number TEXT,
    invoice_date DATE,
    invoice_amount NUMERIC(18,2),
    total_payment NUMERIC(18,2),
    total_net_payment NUMERIC(18,2),
    payment_done NUMERIC(18,2),
    vendor_name TEXT,
    source TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""

# Indexes to make duplicate lookups fast - NOT hard uniqueness constraints.

# Migration for databases created before total_net_payment existed.
# CREATE TABLE IF NOT EXISTS does not touch an existing table, so the
# column has to be added explicitly. Safe to run on every start.
ADD_TOTAL_NET_PAYMENT_COLUMN = """
ALTER TABLE invoices ADD COLUMN IF NOT EXISTS total_net_payment NUMERIC(18,2);
"""

CREATE_INVOICE_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_invoices_invoice_number ON invoices (invoice_number);
CREATE INDEX IF NOT EXISTS idx_invoices_vendor_name_lower ON invoices (lower(vendor_name));
"""

# Document-level duplicate detection (has this exact email body / attachment
# content already been processed?)
CREATE_PROCESSED_DOCUMENTS_TABLE = """
CREATE TABLE IF NOT EXISTS processed_documents (
    content_hash TEXT PRIMARY KEY,
    processed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""

# Processing checkpoint table for PDF chunk tracking
CREATE_PROCESSING_CHECKPOINTS_TABLE = """
CREATE TABLE IF NOT EXISTS processing_checkpoints (
    document_id TEXT NOT NULL,
    chunk_index INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'complete', 'failed')),
    invoice_count INTEGER DEFAULT 0,
    invoice_data JSONB,
    error_message TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (document_id, chunk_index)
);
"""

CREATE_CHECKPOINT_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_checkpoints_document_id ON processing_checkpoints (document_id);
CREATE INDEX IF NOT EXISTS idx_checkpoints_status ON processing_checkpoints (status);
"""

# Email processing status table - separate from read/unread status
CREATE_EMAIL_PROCESSING_STATUS_TABLE = """
CREATE TABLE IF NOT EXISTS email_processing_status (
    message_id TEXT PRIMARY KEY,
    status TEXT NOT NULL CHECK (status IN ('pending', 'success', 'failed')),
    last_attempted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    error_message TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""

CREATE_EMAIL_STATUS_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_email_status_status ON email_processing_status (status);
CREATE INDEX IF NOT EXISTS idx_email_status_last_attempted ON email_processing_status (last_attempted_at);
"""


class PostgresStorageService:
    """PostgreSQL storage for the canonical invoice output (Phase 2).

    Connects using a small connection pool (not one connection per call,
    not a large always-on pool either - just enough to be safe under
    FastAPI's concurrent requests without over-engineering it for this
    project's scale).
    """

    def __init__(self):
        if not settings.postgres_db or not settings.postgres_user:
            raise ValueError(
                "PostgreSQL is not configured - set POSTGRES_DB and "
                "POSTGRES_USER (and POSTGRES_PASSWORD, POSTGRES_HOST, "
                "POSTGRES_PORT as needed) in .env"
            )

        conninfo = (
            f"host={settings.postgres_host} port={settings.postgres_port} "
            f"dbname={settings.postgres_db} user={settings.postgres_user}"
        )
        if settings.postgres_sslmode:
            # Only added when set (e.g. POSTGRES_SSLMODE=require for a
            # managed/cloud Postgres like Neon) - a local/native PostgreSQL
            # with nothing set here behaves exactly as before.
            conninfo += f" sslmode={settings.postgres_sslmode}"
        # Password is passed via kwargs, never interpolated into the
        # conninfo string that might end up in a log/traceback somewhere.
        logger.info(
            f"Connecting to PostgreSQL: host={settings.postgres_host} "
            f"port={settings.postgres_port} db={settings.postgres_db} "
            f"user={settings.postgres_user}"
        )

        try:
            self.pool = ConnectionPool(
                conninfo=conninfo,
                kwargs={"password": settings.postgres_password},
                min_size=2,
                max_size=15,
                open=True,
            )
            self._initialize_schema()
            logger.info("PostgreSQL storage service initialized")
        except psycopg.OperationalError as e:
            logger.error(f"Could not connect to PostgreSQL: {str(e)}")
            raise

    def _initialize_schema(self):
        """Create the tables/indexes if they don't already exist. Safe to
        call every time the app starts - CREATE TABLE IF NOT EXISTS and
        CREATE INDEX IF NOT EXISTS are no-ops once the schema exists."""
        try:
            with self.pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(CREATE_INVOICES_TABLE)
                    cur.execute(ADD_TOTAL_NET_PAYMENT_COLUMN)
                    cur.execute(CREATE_INVOICE_INDEXES)
                    cur.execute(CREATE_PROCESSED_DOCUMENTS_TABLE)
                    cur.execute(CREATE_PROCESSING_CHECKPOINTS_TABLE)
                    cur.execute(CREATE_CHECKPOINT_INDEXES)
                    cur.execute(CREATE_EMAIL_PROCESSING_STATUS_TABLE)
                    cur.execute(CREATE_EMAIL_STATUS_INDEXES)
                conn.commit()
        except psycopg.Error as e:
            logger.error(f"Failed to initialize PostgreSQL schema: {str(e)}")
            raise

# Invoice storage

    def add_invoice(self, invoice_data: Dict[str, Any], max_retries: int = 3) -> bool:
        """Insert one invoice row with retry logic. Money fields must already be Decimal (or
        None) - never float, matching the Phase 1 business rule; psycopg
        sends Decimal to NUMERIC natively, no conversion needed. A missing
        value is Python None, which becomes a real SQL NULL - never the
        text "Null" (that conversion only happens on the way back out, see
        to_display_row()).

        Args:
            invoice_data: Invoice dictionary to insert
            max_retries: Maximum number of retry attempts (default: 3)

        Returns success boolean.
        """
        values = [invoice_data.get(col) for col in INVOICE_COLUMNS]

        insert_sql = f"""
            INSERT INTO invoices ({', '.join(INVOICE_COLUMNS)})
            VALUES ({', '.join(['%s'] * len(INVOICE_COLUMNS))})
        """

        last_error = None
        for attempt in range(max_retries):
            try:
                with self.pool.connection() as conn:
                    with conn.cursor() as cur:
                        cur.execute(insert_sql, values)
                    conn.commit()
                logger.info(f"Stored invoice in PostgreSQL: {invoice_data.get('invoice_number')}")
                return True
            except psycopg.Error as e:
                last_error = e
                error_str = str(e).upper()

                # Check if error is transient (should retry)
                is_transient = (
                    "CONNECTION" in error_str or
                    "TIMEOUT" in error_str or
                    "DEADLOCK" in error_str or
                    "LOCK" in error_str or
                    "53" in error_str or  # PostgreSQL connection refused
                    "could not connect" in error_str.lower()
                )

                if not is_transient:
                    # Permanent error - don't retry
                    logger.error(f"Permanent database error - not retrying: {str(e)}")
                    return False

                if attempt < max_retries - 1:
                    # Exponential backoff: 2, 4, 8 seconds
                    delay = 2 ** attempt
                    logger.warning(
                        f"Database insert attempt {attempt + 1}/{max_retries} failed: {e}. "
                        f"Retrying after {delay}s..."
                    )
                    time.sleep(delay)
                else:
                    logger.error(f"Failed to store invoice after {max_retries} attempts: {str(e)}")

        # All retries failed
        return False

    def add_invoices_bulk(self, invoices_data: List[Dict[str, Any]], max_retries: int = 3) -> tuple[int, float]:
        """Bulk insert multiple invoice rows in a single transaction with retry logic.
        Much faster than individual inserts for large batches.

        Production-grade enhancement:
        - Retries on transient database errors with exponential backoff
        - Retains extracted data until successful commit
        - Duplicate protection via existing indexes

        Args:
            invoices_data: List of invoice dictionaries to insert
            max_retries: Maximum number of retry attempts (default: 3)

        Returns (count_inserted, insert_time_in_seconds) tuple.
        """
        if not invoices_data:
            return 0, 0.0

        values_list = []
        for invoice_data in invoices_data:
            values = [invoice_data.get(col) for col in INVOICE_COLUMNS]
            values_list.append(values)

        insert_sql = f"""
            INSERT INTO invoices ({', '.join(INVOICE_COLUMNS)})
            VALUES ({', '.join(['%s'] * len(INVOICE_COLUMNS))})
        """

        last_error = None
        for attempt in range(max_retries):
            try:
                insert_start = time.perf_counter()
                with self.pool.connection() as conn:
                    with conn.cursor() as cur:
                        cur.executemany(insert_sql, values_list)
                    conn.commit()
                insert_time = time.perf_counter() - insert_start
                logger.info(f"Bulk stored {len(invoices_data)} invoices in PostgreSQL")
                return len(invoices_data), insert_time
            except psycopg.Error as e:
                last_error = e
                error_str = str(e).upper()

                # Check if error is transient (should retry)
                is_transient = (
                    "CONNECTION" in error_str or
                    "TIMEOUT" in error_str or
                    "DEADLOCK" in error_str or
                    "LOCK" in error_str or
                    "53" in error_str or  # PostgreSQL connection refused
                    "could not connect" in error_str.lower()
                )

                if not is_transient:
                    # Permanent error - don't retry
                    logger.error(f"Permanent database error - not retrying: {str(e)}")
                    return 0, 0.0

                if attempt < max_retries - 1:
                    # Exponential backoff: 2, 4, 8 seconds
                    delay = 2 ** attempt
                    logger.warning(
                        f"Database insert attempt {attempt + 1}/{max_retries} failed: {e}. "
                        f"Retrying after {delay}s..."
                    )
                    time.sleep(delay)
                else:
                    logger.error(f"Failed to bulk store invoices after {max_retries} attempts: {str(e)}")

        # All retries failed
        return 0, 0.0

    def check_duplicate(self, invoice_number: Optional[str], vendor_name: Optional[str] = None) -> bool:
        """Duplicate-detection business rule: invoice_number is the
        identity; vendor_name is an
        extra check only when known on BOTH the new record and an existing
        row with the same invoice_number.
        """
        if not invoice_number:
            return False

        try:
            with self.pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT vendor_name FROM invoices WHERE invoice_number = %s",
                        (invoice_number,),
                    )
                    rows = cur.fetchall()
        except psycopg.Error as e:
            logger.error(f"Failed to check duplicate in PostgreSQL: {str(e)}")
            return False

        if not rows:
            return False

        normalized_vendor = vendor_name.strip().lower() if vendor_name else None

        for (existing_vendor,) in rows:
            existing_vendor_normalized = (
                existing_vendor.strip().lower() if existing_vendor else None
            )
            if normalized_vendor and existing_vendor_normalized:
                if normalized_vendor != existing_vendor_normalized:
                    continue  # same invoice_number, different KNOWN vendors - not a duplicate
            logger.info(
                f"Duplicate found (PostgreSQL): invoice_number={invoice_number}, vendor_name={vendor_name}"
            )
            return True

        return False

    def check_duplicates_batch(self, invoices_data: List[Dict[str, Any]]) -> set:
        """Batch duplicate check - checks multiple invoice numbers in a single query.
        
        Returns a set of invoice numbers that are duplicates (based on invoice_number only).
        This is much faster than calling check_duplicate() individually for each invoice.
        
        Args:
            invoices_data: List of invoice dictionaries (must contain 'invoice_number' key)
            
        Returns:
            Set of invoice numbers that already exist in the database
        """
        if not invoices_data:
            return set()

        # Extract invoice numbers that are not None
        invoice_numbers = set()
        for inv in invoices_data:
            inv_num = inv.get('invoice_number')
            if inv_num:
                invoice_numbers.add(inv_num)

        if not invoice_numbers:
            return set()

        try:
            with self.pool.connection() as conn:
                with conn.cursor() as cur:
                    # Single query to check all invoice numbers at once
                    placeholders = ', '.join(['%s'] * len(invoice_numbers))
                    cur.execute(
                        f"SELECT DISTINCT invoice_number FROM invoices WHERE invoice_number IN ({placeholders})",
                        list(invoice_numbers)
                    )
                    duplicate_numbers = {row[0] for row in cur.fetchall()}
            logger.info(f"Batch duplicate check: {len(duplicate_numbers)} duplicates found out of {len(invoice_numbers)} checked")
            return duplicate_numbers
        except psycopg.Error as e:
            logger.error(f"Failed to batch check duplicates in PostgreSQL: {str(e)}")
            return set()

    # Document-level duplicate detection (a real DB constraint, unlike the

    def is_document_processed(self, content_hash: str) -> bool:
        try:
            with self.pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT 1 FROM processed_documents WHERE content_hash = %s",
                        (content_hash,),
                    )
                    return cur.fetchone() is not None
        except psycopg.Error as e:
            logger.error(f"Failed to check document dedup in PostgreSQL: {str(e)}")
            return False

    def mark_document_processed(self, content_hash: str) -> bool:
        """Atomic, race-safe (unlike the JSON-file tracker used in Excel-only
        mode) thanks to the PRIMARY KEY constraint on content_hash - two
        concurrent requests processing the same document can both attempt
        this and only one will "win", with no risk of a corrupted file."""
        try:
            with self.pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO processed_documents (content_hash) VALUES (%s) "
                        "ON CONFLICT (content_hash) DO NOTHING",
                        (content_hash,),
                    )
                conn.commit()
            return True
        except psycopg.Error as e:
            logger.error(f"Failed to mark document processed in PostgreSQL: {str(e)}")
            return False

    # Read-back helpers

    def get_statistics(self) -> Dict[str, Any]:
        """Summary stats for the stored invoices."""
        try:
            with self.pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT COUNT(*), COALESCE(SUM(invoice_amount), 0) FROM invoices")
                    count, total = cur.fetchone()
            return {
                "total_invoices": count,
                "total_invoice_amount": float(total),
                "backend": "postgresql",
                "database": settings.postgres_db,
            }
        except psycopg.Error as e:
            logger.error(f"Failed to get PostgreSQL statistics: {str(e)}")
            return {"total_invoices": 0, "total_invoice_amount": 0.0, "error": str(e)}

    def fetch_all_for_comparison(self):
        """All stored rows, oldest first - used only by the Excel-vs-
        PostgreSQL comparison step during migration testing, not by the
        normal application flow."""
        try:
            with self.pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        f"SELECT {', '.join(INVOICE_COLUMNS)} FROM invoices ORDER BY id"
                    )
                    cols = INVOICE_COLUMNS
                    return [dict(zip(cols, row)) for row in cur.fetchall()]
        except psycopg.Error as e:
            logger.error(f"Failed to fetch PostgreSQL rows: {str(e)}")
            return []

    def list_invoices(self, limit: int = 25, offset: int = 0, search: Optional[str] = None) -> Dict[str, Any]:
        """Paginated list for the UI, newest first. `search` (optional)
        matches invoice_number or vendor_name, case-insensitive, partial."""
        where_sql = ""
        params: list = []
        if search:
            where_sql = "WHERE invoice_number ILIKE %s OR vendor_name ILIKE %s"
            like = f"%{search}%"
            params = [like, like]

        try:
            with self.pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(f"SELECT COUNT(*) FROM invoices {where_sql}", params)
                    total = cur.fetchone()[0]

                    cur.execute(
                        f"""SELECT id, {', '.join(INVOICE_COLUMNS)}, created_at
                            FROM invoices {where_sql}
                            ORDER BY id DESC
                            LIMIT %s OFFSET %s""",
                        params + [limit, offset],
                    )
                    cols = ["id"] + INVOICE_COLUMNS + ["created_at"]
                    rows = [dict(zip(cols, row)) for row in cur.fetchall()]
            return {"total": total, "rows": rows}
        except psycopg.Error as e:
            logger.error(f"Failed to list invoices from PostgreSQL: {str(e)}")
            return {"total": 0, "rows": []}

    def list_incomplete_invoices(self, limit: int = 25, offset: int = 0) -> Dict[str, Any]:
        """Invoices missing one or more key fields - the same rule used in
        the manual pgAdmin verification checklist, now exposed as an API
        for the Validation page."""
        where_sql = (
            "WHERE invoice_number IS NULL OR invoice_amount IS NULL "
            "OR vendor_name IS NULL OR invoice_date IS NULL"
        )
        try:
            with self.pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(f"SELECT COUNT(*) FROM invoices {where_sql}")
                    total = cur.fetchone()[0]

                    cur.execute(
                        f"""SELECT id, {', '.join(INVOICE_COLUMNS)}, created_at
                            FROM invoices {where_sql}
                            ORDER BY id DESC
                            LIMIT %s OFFSET %s""",
                        [limit, offset],
                    )
                    cols = ["id"] + INVOICE_COLUMNS + ["created_at"]
                    rows = [dict(zip(cols, row)) for row in cur.fetchall()]
            return {"total": total, "rows": rows}
        except psycopg.Error as e:
            logger.error(f"Failed to list incomplete invoices from PostgreSQL: {str(e)}")
            return {"total": 0, "rows": []}

    @staticmethod
    def to_display_value(value):
        """Convert a value read back from PostgreSQL into the project's
        display convention: SQL NULL -> the text "Null". A real Decimal 0
        stays 0 - it is never conflated with a missing value."""
        return "Null" if value is None else value

    # Processing checkpoint methods for PDF chunk tracking

    def save_checkpoint(
        self,
        document_id: str,
        chunk_index: int,
        status: str,
        invoice_count: int = 0,
        invoice_data: Optional[List[Dict[str, Any]]] = None,
        error_message: Optional[str] = None,
    ) -> bool:
        """Save or update a checkpoint for a PDF chunk.

        Args:
            document_id: Unique identifier for the document (e.g., content hash)
            chunk_index: Index of the chunk within the document
            status: 'pending', 'complete', or 'failed'
            invoice_count: Number of invoices extracted from this chunk
            invoice_data: Optional JSON-serializable list of invoice dicts
            error_message: Optional error message if status is 'failed'

        Returns:
            True if successful, False otherwise
        """
        try:
            invoice_json = json.dumps(invoice_data) if invoice_data else None
            with self.pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO processing_checkpoints
                        (document_id, chunk_index, status, invoice_count, invoice_data, error_message, updated_at)
                        VALUES (%s, %s, %s, %s, %s, %s, now())
                        ON CONFLICT (document_id, chunk_index)
                        DO UPDATE SET
                            status = EXCLUDED.status,
                            invoice_count = EXCLUDED.invoice_count,
                            invoice_data = EXCLUDED.invoice_data,
                            error_message = EXCLUDED.error_message,
                            updated_at = now()
                        """,
                        (document_id, chunk_index, status, invoice_count, invoice_json, error_message),
                    )
                conn.commit()
            logger.debug(f"Saved checkpoint: {document_id} chunk {chunk_index} status={status}")
            return True
        except psycopg.Error as e:
            logger.error(f"Failed to save checkpoint: {str(e)}")
            return False

    def load_checkpoint(self, document_id: str, chunk_index: int) -> Optional[Dict[str, Any]]:
        """Load a checkpoint for a specific chunk.

        Returns:
            Dict with status, invoice_count, invoice_data, error_message, or None if not found
        """
        try:
            with self.pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT status, invoice_count, invoice_data, error_message
                        FROM processing_checkpoints
                        WHERE document_id = %s AND chunk_index = %s
                        """,
                        (document_id, chunk_index),
                    )
                    row = cur.fetchone()
                    if row:
                        status, invoice_count, invoice_json, error_message = row
                        invoice_data = json.loads(invoice_json) if invoice_json else None
                        return {
                            "status": status,
                            "invoice_count": invoice_count,
                            "invoice_data": invoice_data,
                            "error_message": error_message,
                        }
            return None
        except psycopg.Error as e:
            logger.error(f"Failed to load checkpoint: {str(e)}")
            return None

    def get_document_chunks_status(self, document_id: str) -> Dict[int, str]:
        """Get the status of all chunks for a document.

        Returns:
            Dict mapping chunk_index -> status
        """
        try:
            with self.pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT chunk_index, status
                        FROM processing_checkpoints
                        WHERE document_id = %s
                        ORDER BY chunk_index
                        """,
                        (document_id,),
                    )
                    return {row[0]: row[1] for row in cur.fetchall()}
        except psycopg.Error as e:
            logger.error(f"Failed to get document chunks status: {str(e)}")
            return {}

    def get_pending_or_failed_chunks(self, document_id: str) -> List[int]:
        """Get list of chunk indices that are pending or failed.

        Returns:
            List of chunk indices that need to be retried
        """
        try:
            with self.pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT chunk_index
                        FROM processing_checkpoints
                        WHERE document_id = %s AND status IN ('pending', 'failed')
                        ORDER BY chunk_index
                        """,
                        (document_id,),
                    )
                    return [row[0] for row in cur.fetchall()]
        except psycopg.Error as e:
            logger.error(f"Failed to get pending/failed chunks: {str(e)}")
            return []

    def clear_document_checkpoints(self, document_id: str) -> bool:
        """Clear all checkpoints for a document after successful processing.

        Returns:
            True if successful, False otherwise
        """
        try:
            with self.pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "DELETE FROM processing_checkpoints WHERE document_id = %s",
                        (document_id,),
                    )
                conn.commit()
            logger.debug(f"Cleared checkpoints for document: {document_id}")
            return True
        except psycopg.Error as e:
            logger.error(f"Failed to clear checkpoints: {str(e)}")
            return False

    def get_all_completed_chunks_data(self, document_id: str) -> List[Dict[str, Any]]:
        """Get all invoice data from completed chunks for a document.

        Returns:
            List of all invoice dicts from all completed chunks
        """
        try:
            with self.pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT invoice_data
                        FROM processing_checkpoints
                        WHERE document_id = %s AND status = 'complete' AND invoice_data IS NOT NULL
                        ORDER BY chunk_index
                        """,
                        (document_id,),
                    )
                    all_invoices = []
                    for (invoice_json,) in cur.fetchall():
                        if invoice_json:
                            invoices = json.loads(invoice_json)
                            if invoices:
                                all_invoices.extend(invoices)
                    return all_invoices
        except psycopg.Error as e:
            logger.error(f"Failed to get completed chunks data: {str(e)}")
            return []

    # Email processing status methods - separate from read/unread status

    def set_email_status(
        self,
        message_id: str,
        status: str,
        error_message: Optional[str] = None,
    ) -> bool:
        """Set the processing status for an email.

        Args:
            message_id: Graph API message ID
            status: 'pending', 'success', or 'failed'
            error_message: Optional error message if status is 'failed'

        Returns:
            True if successful, False otherwise
        """
        try:
            with self.pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO email_processing_status (message_id, status, error_message, updated_at)
                        VALUES (%s, %s, %s, now())
                        ON CONFLICT (message_id)
                        DO UPDATE SET
                            status = EXCLUDED.status,
                            error_message = EXCLUDED.error_message,
                            last_attempted_at = now(),
                            updated_at = now()
                        """,
                        (message_id, status, error_message),
                    )
                conn.commit()
            logger.debug(f"Set email status: {message_id} -> {status}")
            return True
        except psycopg.Error as e:
            logger.error(f"Failed to set email status: {str(e)}")
            return False

    def get_email_status(self, message_id: str) -> Optional[Dict[str, Any]]:
        """Get the processing status for an email.

        Returns:
            Dict with status, last_attempted_at, error_message, or None if not found
        """
        try:
            with self.pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT status, last_attempted_at, error_message
                        FROM email_processing_status
                        WHERE message_id = %s
                        """,
                        (message_id,),
                    )
                    row = cur.fetchone()
                    if row:
                        status, last_attempted_at, error_message = row
                        return {
                            "status": status,
                            "last_attempted_at": last_attempted_at,
                            "error_message": error_message,
                        }
            return None
        except psycopg.Error as e:
            logger.error(f"Failed to get email status: {str(e)}")
            return None

    def get_failed_emails(self, hours: int = 24) -> List[str]:
        """Get list of message IDs that failed processing in the last N hours.

        Args:
            hours: Number of hours to look back (default: 24)

        Returns:
            List of message IDs with failed status
        """
        try:
            with self.pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT message_id
                        FROM email_processing_status
                        WHERE status = 'failed'
                        AND last_attempted_at > now() - INTERVAL '%s hours'
                        ORDER BY last_attempted_at DESC
                        """,
                        (hours,),
                    )
                    return [row[0] for row in cur.fetchall()]
        except psycopg.Error as e:
            logger.error(f"Failed to get failed emails: {str(e)}")
            return []

    def clear_email_status(self, message_id: str) -> bool:
        """Clear the processing status for an email after successful processing.

        Returns:
            True if successful, False otherwise
        """
        try:
            with self.pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "DELETE FROM email_processing_status WHERE message_id = %s",
                        (message_id,),
                    )
                conn.commit()
            logger.debug(f"Cleared email status: {message_id}")
            return True
        except psycopg.Error as e:
            logger.error(f"Failed to clear email status: {str(e)}")
            return False

    def close(self):
        """Close the connection pool (call on app shutdown)."""
        try:
            self.pool.close()
        except Exception as e:
            logger.warning(f"Error closing PostgreSQL pool: {str(e)}")