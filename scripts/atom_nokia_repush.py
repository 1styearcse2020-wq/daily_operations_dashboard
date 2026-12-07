import os
import json
import logging
import requests
import cx_Oracle
import pandas as pd
from datetime import datetime

from src.config import PROJECT_ROOT, _load_env_file

_load_env_file(PROJECT_ROOT / ".env", override=False)

# ==============================================================================
# MODULE 1: CONFIGURATION & LOGGING SETUP
# Actions performed:
# - Configures timestamped console logging for every action in the pipeline.
# - Defines table names and reads connection settings from the environment.
# ==============================================================================

logging.basicConfig(
    format='%(asctime)s - %(levelname)s - [%(funcName)s] - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)

TASKS_TABLE = "OMHB01S2.TASKS"
NOKIA_TABLE = "ilink.order_status_unique1"

APP_DIR = str(PROJECT_ROOT)

# Report Directory Path (inside the dashboard app: reports/repush/)
REPORT_DIR = os.path.join(APP_DIR, "reports", "repush")

def _required_env(name: str) -> str:
    value = os.getenv(name)
    if value is None or not value.strip():
        raise RuntimeError(f"Required environment variable {name} is not set")
    return value

# Set True to test payload extraction & CSV outputs without calling FlowOne API;
# Set False for live FlowOne repush.
def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise RuntimeError(f"Environment variable {name} must be true or false")


DRY_RUN = _env_bool("REPUSH_DRY_RUN", False)


# ==============================================================================
# DATABASE CONNECTIONS
# These return a connection object. The shared all_connections functions take
# SQL and return rows, so they cannot be used by this script.
# ==============================================================================

def atom_connections():
    return cx_Oracle.connect(
        user=_required_env("REPUSH_ATOM_DB_USERNAME"),
        password=_required_env("REPUSH_ATOM_DB_PASSWORD"),
        dsn=_required_env("REPUSH_ATOM_DB_DSN"),
    )


def nokia_connection():
    return cx_Oracle.connect(
        user=_required_env("REPUSH_NOKIA_DB_USERNAME"),
        password=_required_env("REPUSH_NOKIA_DB_PASSWORD"),
        dsn=_required_env("REPUSH_NOKIA_DB_DSN"),
    )


# ==============================================================================
# CONNECTION UNPACKING HELPER
# Supports functions that return either:
# - a DB connection object directly (`conn`), or
# - a `(conn, cursor)` tuple (`conn, cursor`).
# ==============================================================================

def _open_connection(conn_factory, label: str):
    logger.info("Opening %s connection...", label)
    result = conn_factory()

    if isinstance(result, tuple) and len(result) == 2:
        conn, cursor = result
    else:
        conn = result
        cursor = conn.cursor()

    logger.info("%s connection established successfully.", label)
    return conn, cursor


# ==============================================================================
# MODULE 2: DATABASE RECONCILIATION (ATOM vs. NOKIA)
# Actions performed:
# - Calls atom_connections() to fetch distinct Nokia-bound ORDR_NMBRs in range.
# - Calls nokia_connection() to query ORDER_NO in batches of 900.
# - Compares Atom vs. Nokia and isolates ONLY the orders missing in Nokia.
# ==============================================================================

def fetch_atom_orders(start_dt: str, end_dt: str) -> pd.DataFrame:
    atom_conn, atom_cursor = _open_connection(atom_connections, "Atom")

    try:
        logger.info(
            "Fetching distinct Nokia-bound orders from %s between '%s' and '%s'...",
            TASKS_TABLE,
            start_dt,
            end_dt
        )
        atom_query = f"""
            SELECT DISTINCT ORDR_NMBR
            FROM {TASKS_TABLE}
            WHERE strt_tmst BETWEEN TO_TIMESTAMP(:start_dt, 'DD-MON-RR HH:MI:SS AM')
                                AND TO_TIMESTAMP(:end_dt, 'DD-MON-RR HH:MI:SS AM')
              AND task_grup LIKE '%Nokia%'
              AND INTF_ID != '78'
              AND ORDR_NMBR IS NOT NULL
        """
        atom_cursor.execute(atom_query, {'start_dt': start_dt, 'end_dt': end_dt})

        columns = [col[0] for col in atom_cursor.description]
        atom_rows = atom_cursor.fetchall()
        df = pd.DataFrame(atom_rows, columns=columns)
        logger.info("Fetched %d distinct orders from Atom DB.", len(df))
        return df
    finally:
        try:
            atom_cursor.close()
        finally:
            atom_conn.close()
        logger.info("Closed Atom DB connection.")


def find_missing_nokia_orders(atom_df: pd.DataFrame) -> pd.DataFrame:
    order_ids = atom_df['ORDR_NMBR'].astype(str).tolist()
    logger.info("Preparing to compare %d Atom orders against Nokia DB...", len(order_ids))

    nokia_conn, nokia_cursor = _open_connection(nokia_connection, "Nokia")

    existing_orders = set()
    chunk_size = 900
    total_chunks = (len(order_ids) + chunk_size - 1) // chunk_size

    try:
        for batch_num, i in enumerate(range(0, len(order_ids), chunk_size), start=1):
            chunk = order_ids[i:i + chunk_size]
            logger.info("Querying Nokia DB batch %d/%d (%d orders)...", batch_num, total_chunks, len(chunk))

            placeholders = ','.join([f':id{j}' for j in range(len(chunk))])
            bind_vars = {f'id{j}': val for j, val in enumerate(chunk)}

            nokia_query = f"""
                SELECT BASE_ORDER
                FROM {NOKIA_TABLE}
                WHERE BASE_ORDER IN ({placeholders})
            """
            nokia_cursor.execute(nokia_query, bind_vars)
            batch_matches = [str(row[0]) for row in nokia_cursor.fetchall() if row[0] is not None]
            existing_orders.update(batch_matches)
            logger.info("Batch %d/%d matched %d orders in Nokia DB.", batch_num, total_chunks, len(batch_matches))
    finally:
        try:
            nokia_cursor.close()
        finally:
            nokia_conn.close()
        logger.info("Closed Nokia DB connection.")

    logger.info("Comparing Atom orders against %d matched Nokia orders...", len(existing_orders))
    atom_df['ORDR_NMBR_STR'] = atom_df['ORDR_NMBR'].astype(str)
    missing_df = (
        atom_df[~atom_df['ORDR_NMBR_STR'].isin(existing_orders)]
        .drop(columns=['ORDR_NMBR_STR'])
        .copy()
    )
    atom_df.drop(columns=['ORDR_NMBR_STR'], inplace=True)

    logger.info(
        "Comparison complete: Total Atom=%d | Found in Nokia=%d | Missing in Nokia=%d",
        len(atom_df),
        len(existing_orders),
        len(missing_df)
    )
    return missing_df


# ==============================================================================
# MODULE 3: DIRECT PROV_RQST LOB EXTRACTION FROM OMHB01S2.TASKS
# Actions performed:
# - Executes the PROV_RQST query ONLY for orders missing in Nokia.
# - Reads full PROV_RQST LOB, unwraps outer quotes if present, and parses JSON.
# ==============================================================================

def fetch_direct_payload(cursor, order_id: str):
    logger.info("[%s] Fetching PROV_RQST payload from %s...", order_id, TASKS_TABLE)
    query = f"""
        SELECT ORDR_NMBR, PROV_RQST
        FROM {TASKS_TABLE}
        WHERE ORDR_NMBR = :order_id
          AND task_grup LIKE '%Nokia%'
          AND INTF_ID != '78'
    """
    cursor.execute(query, order_id=order_id)
    rows = cursor.fetchall()

    if not rows:
        logger.warning("[%s] No matching row found in %s.", order_id, TASKS_TABLE)
        return None

    for row in rows:
        lob_data = row[1]
        if not lob_data:
            continue

        raw = lob_data.read() if hasattr(lob_data, "read") else lob_data
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", errors="replace")

        cleaned = raw.strip()

        # Unwrap outer quotes; un-double inner quotes for CSV-style JSON
        if cleaned.startswith('"') and cleaned.endswith('"'):
            inner = cleaned[1:-1].strip()
            if inner.startswith('{""'):
                inner = inner.replace('""', '"')
            cleaned = inner

        if cleaned.startswith("{"):
            payload_json = json.loads(cleaned)
            logger.info("[%s] Payload extracted and parsed directly from PROV_RQST.", order_id)
            return payload_json

    logger.warning("[%s] PROV_RQST was empty or not valid JSON.", order_id)
    return None


# ==============================================================================
# MODULE 4: FLOWONE OAUTH TOKEN GENERATOR & AUTO-RETRY API CLIENT
# Actions performed:
# - Generates OAuth2 Bearer token from /oauth/token and caches it in memory.
# - Pushes the extracted JSON payload directly to FlowOne API.
# - Automatically refreshes token and retries if HTTP 401 / token expired occurs.
# ==============================================================================

_FLOWONE_ACTIVE_TOKEN = None


def generate_flowone_token() -> str:
    global _FLOWONE_ACTIVE_TOKEN

    auth_url = _required_env("REPUSH_FLOWONE_AUTH_URL")
    logger.info("Calling FlowOne OAuth endpoint (%s) to generate fresh token...", auth_url)

    headers = {"Authorization": _required_env("REPUSH_FLOWONE_BASIC_AUTH")}
    form_data = {
        "grant_type": (None, "password"),
        "username": (None, _required_env("REPUSH_FLOWONE_USERNAME")),
        "password": (None, _required_env("REPUSH_FLOWONE_PASSWORD")),
    }

    response = requests.post(
        auth_url,
        headers=headers,
        files=form_data,
        timeout=30
    )
    response.raise_for_status()

    token_data = response.json()
    token = (
        token_data.get("access_token")
        or token_data.get("token")
        or token_data.get("jwt")
        or token_data.get("data", {}).get("access_token")
    )

    if not token:
        raise ValueError(f"Token field missing in auth response: {response.text[:500]}")

    _FLOWONE_ACTIVE_TOKEN = token
    logger.info("Fresh FlowOne OAuth token generated and cached successfully.")
    return _FLOWONE_ACTIVE_TOKEN


def get_flowone_token(force_refresh: bool = False) -> str:
    global _FLOWONE_ACTIVE_TOKEN

    if force_refresh or not _FLOWONE_ACTIVE_TOKEN:
        return generate_flowone_token()

    return _FLOWONE_ACTIVE_TOKEN


def is_token_expired_response(response) -> bool:
    if response.status_code == 401:
        return True

    body_lower = (response.text or "").lower()
    expired_indicators = (
        "token expired",
        "expired token",
        "jwt expired",
        "invalid token",
        "token is expired",
        "unauthorized"
    )
    return any(phrase in body_lower for phrase in expired_indicators)


def send_to_flowone(order_id: str, payload: dict, max_token_retries: int = 2) -> dict:
    if DRY_RUN:
        logger.info("[%s] DRY_RUN enabled: Payload ready; skipping live FlowOne API call.", order_id)
        return {
            "status": "DRY_RUN",
            "http_status": "",
            "response": "Payload extracted; API not called"
        }

    for attempt in range(1, max_token_retries + 1):
        token = get_flowone_token(force_refresh=(attempt > 1))

        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}"
        }

        logger.info("[%s] Pushing payload directly to FlowOne API (attempt %d/%d)...", order_id, attempt, max_token_retries)
        response = requests.post(
            _required_env("REPUSH_FLOWONE_URL"),
            headers=headers,
            json=payload,
            timeout=60
        )

        # Only retry failed responses, so a successful push is never sent twice
        if not response.ok and is_token_expired_response(response):
            logger.warning(
                "[%s] FlowOne token expired (HTTP %s). Refreshing token and retrying...",
                order_id,
                response.status_code
            )
            if attempt == max_token_retries:
                response.raise_for_status()
            continue

        response.raise_for_status()
        logger.info("[%s] FlowOne API repush succeeded (HTTP %s).", order_id, response.status_code)

        return {
            "status": "SUCCESS",
            "http_status": response.status_code,
            "response": response.text[:2000]
        }


# ==============================================================================
# MODULE 5: MISSING ORDER BATCH FETCHER & DIRECT REPUSH PROCESSOR
# Actions performed:
# - Uses atom_connections() once and loops ONLY over orders missing in Nokia.
# - Fetches PROV_RQST directly; if missing for an order, skips/leaves that order.
# - Sends the exact JSON directly to FlowOne without altering anything.
# ==============================================================================

def process_and_repush_missing_orders(missing_df: pd.DataFrame):
    all_results = []
    success_results = []

    if missing_df.empty:
        return pd.DataFrame(all_results), pd.DataFrame(success_results)

    atom_conn, atom_cursor = _open_connection(atom_connections, "Atom (CLOB Extraction)")
    total_missing = len(missing_df)

    try:
        for idx, (_, row) in enumerate(missing_df.iterrows(), start=1):
            order_id = str(row["ORDR_NMBR"])
            logger.info("--- Processing missing order %d/%d: %s ---", idx, total_missing, order_id)

            record = {
                "ORDR_NMBR": order_id,
                "PUSH_STATUS": "",
                "HTTP_STATUS": "",
                "API_MESSAGE": "",
                "PAYLOAD": ""
            }

            try:
                payload = fetch_direct_payload(atom_cursor, order_id)

                if payload is None:
                    logger.warning("[%s] Missing PROV_RQST data; leaving order skipped.", order_id)
                    record["PUSH_STATUS"] = "SKIPPED_MISSING_DATA"
                    record["API_MESSAGE"] = "No valid PROV_RQST payload found in OMHB01S2.TASKS"
                    all_results.append(record)
                    continue

                record["PAYLOAD"] = json.dumps(payload, ensure_ascii=False)

                api_result = send_to_flowone(order_id, payload)
                record["PUSH_STATUS"] = api_result["status"]
                record["HTTP_STATUS"] = api_result["http_status"]
                record["API_MESSAGE"] = api_result["response"]

                if api_result["status"] in ("SUCCESS", "DRY_RUN"):
                    success_results.append(record.copy())

            except requests.exceptions.RequestException as exc:
                record["PUSH_STATUS"] = "API_ERROR"
                record["API_MESSAGE"] = str(exc)
                logger.error("[%s] FlowOne API request failed: %s", order_id, str(exc))

            except Exception as exc:
                record["PUSH_STATUS"] = "SKIPPED_ERROR"
                record["API_MESSAGE"] = str(exc)
                logger.warning("[%s] Leaving order due to error: %s", order_id, str(exc))

            all_results.append(record)

    finally:
        try:
            atom_cursor.close()
        finally:
            atom_conn.close()
        logger.info("Closed Atom DB PROV_RQST extraction connection.")

    return pd.DataFrame(all_results), pd.DataFrame(success_results)


# ==============================================================================
# MODULE 6: CSV REPORT GENERATION
# Actions performed:
# - Creates REPORT_DIR if missing and writes Atom, Missing, Success, and Audit CSVs.
# ==============================================================================

def create_csv_reports(atom_df: pd.DataFrame, missing_df: pd.DataFrame, success_df: pd.DataFrame, all_results_df: pd.DataFrame):
    os.makedirs(REPORT_DIR, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    atom_csv_path = os.path.abspath(os.path.join(REPORT_DIR, f"atom_orders_{timestamp}.csv"))
    logger.info("Writing Atom orders CSV report (%d rows) to %s...", len(atom_df), atom_csv_path)
    atom_df.to_csv(atom_csv_path, index=False)

    missing_csv_path = os.path.abspath(os.path.join(REPORT_DIR, f"missing_orders_{timestamp}.csv"))
    logger.info("Writing missing orders CSV report (%d rows) to %s...", len(missing_df), missing_csv_path)
    missing_df.to_csv(missing_csv_path, index=False)

    success_csv_path = os.path.abspath(os.path.join(REPORT_DIR, f"repush_success_orders_{timestamp}.csv"))
    logger.info("Writing successfully repushed orders CSV report (%d rows) to %s...", len(success_df), success_csv_path)
    success_df.to_csv(success_csv_path, index=False)

    audit_csv_path = os.path.abspath(os.path.join(REPORT_DIR, f"repush_full_audit_{timestamp}.csv"))
    logger.info("Writing full repush audit CSV report (%d rows) to %s...", len(all_results_df), audit_csv_path)
    all_results_df.to_csv(audit_csv_path, index=False)

    return atom_csv_path, missing_csv_path, success_csv_path, audit_csv_path


# ==============================================================================
# MODULE 7: CLI INPUT PROMPTS & MAIN WORKFLOW ORCHESTRATOR
# Actions performed:
# - Prompts for Start and End Date & Time and runs the end-to-end workflow.
# - From the dashboard (Nokia Jobs > Order Repush), Start and End come from the
#   date and time pickers on the page instead of the prompts.
# ==============================================================================

def get_validated_datetime(prompt_msg: str) -> str:
    while True:
        user_input = input(prompt_msg).strip()
        try:
            datetime.strptime(user_input, "%d-%b-%y %I:%M:%S %p")
            return user_input
        except ValueError:
            print("❌ Invalid format! Please use the exact format, e.g., 17-NOV-26 01:00:00 PM")


def main(start_dt: str = None, end_dt: str = None):
    print("🔄 Database Reconciliation & Direct FlowOne Repush Started\n")

    # Start and End from the dashboard UI (already validated there); else ask, as before
    if start_dt is None or end_dt is None:
        start_dt = get_validated_datetime("Enter Start Date & Time (Format: 17-NOV-26 01:00:00 PM): ")

        while True:
            end_dt = get_validated_datetime("Enter End Date & Time (Format: 17-NOV-26 02:00:00 PM): ")
            start_dt_obj = datetime.strptime(start_dt, "%d-%b-%y %I:%M:%S %p")
            end_dt_obj = datetime.strptime(end_dt, "%d-%b-%y %I:%M:%S %p")

            if end_dt_obj >= start_dt_obj:
                break
            print("❌ End Date cannot be earlier than Start Date. Please enter End Date again.")

    print(f"\n⏳ Fetching records from Atom DB and comparing with Nokia DB for range:\n`{start_dt}` to `{end_dt}`...\n")

    try:
        atom_df = fetch_atom_orders(start_dt, end_dt)
        if atom_df.empty:
            logger.info("No orders found in Atom DB for the given time range. Exiting.")
            print("ℹ️ No orders found in Atom DB for the given time range.")
            return

        missing_df = find_missing_nokia_orders(atom_df)
        total_count = len(atom_df)
        missing_count = len(missing_df)

        if missing_count == 0:
            logger.info("All %d Atom orders exist in Nokia DB. Generating reconciliation CSVs...", total_count)
            all_results_df = pd.DataFrame(columns=["ORDR_NMBR", "PUSH_STATUS", "HTTP_STATUS", "API_MESSAGE", "PAYLOAD"])
            success_df = pd.DataFrame(columns=["ORDR_NMBR", "PUSH_STATUS", "HTTP_STATUS", "API_MESSAGE", "PAYLOAD"])
        else:
            all_results_df, success_df = process_and_repush_missing_orders(missing_df)

        atom_csv, missing_csv, success_csv, audit_csv = create_csv_reports(atom_df, missing_df, success_df, all_results_df)

        status_counts = all_results_df['PUSH_STATUS'].value_counts().to_dict() if not all_results_df.empty else {}

        print("\n📊 Reconciliation & Repush Summary")
        print(f"• Mode: {'DRY_RUN (API Not Called)' if DRY_RUN else 'LIVE PUSH'}")
        print(f"• Total Atom Orders: {total_count}")
        print(f"• Missing in Nokia DB: {missing_count}")
        print(f"• Successfully Repushed Orders: {len(success_df)}")
        if status_counts:
            print(f"• Breakdown: {status_counts}")
        print(f"\n📁 Atom Orders CSV:\n{atom_csv}")
        print(f"\n📁 Missing Orders CSV:\n{missing_csv}")
        print(f"\n📁 Success Repushed Orders CSV:\n{success_csv}")
        print(f"\n📁 Full Audit CSV:\n{audit_csv}")

    except Exception as e:
        logger.exception("Critical error during reconciliation and repush workflow")
        print(f"❌ Error occurred during execution: {str(e)}")


if __name__ == '__main__':
    main()
