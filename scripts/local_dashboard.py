from __future__ import annotations

import hashlib
import json
import os
import sys
from datetime import date, datetime
from pathlib import Path

import duckdb
import pandas as pd
import streamlit as st

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import google_drive, up_bank
from scripts.database_lock import DatabaseBusyError, exclusive_file_lock, open_database
from scripts.database_sync import DatabaseSyncError, sync_database_copies
from scripts.category_selection_summary import (
    CATEGORY_DRILLDOWN_CONTAINER_KEY,
    category_selection_summary_html,
)
from scripts.date_presets import DATE_PRESETS, preset_range
from scripts.local_accounts import Account, AccountError, AccountStore
from scripts.local_ingestion import (
    ACCOUNTS_DIR_NAME,
    LocalDatabase,
    LocalSettings,
    account_folders_path,
    add_account_folder,
    load_account_folders,
    vendor_key_sql,
)
from scripts.transaction_categories import (
    DEFAULT_CATEGORY_RULES,
    load_category_matcher,
    slugify_category_id,
)
from scripts.up_bank import UP_SOURCE_SYSTEM

st.set_page_config(page_title="Personal Finance", page_icon="💰", layout="wide")

DEFAULT_DATA_DIR = REPO_ROOT / "local_data"
DATA_DIR = Path(os.getenv("FINANCE_DATA_DIR", str(DEFAULT_DATA_DIR))).resolve()
try:
    DATABASE_PATH = LocalSettings(data_dir=DATA_DIR).database_path
except (OSError, ValueError) as exc:
    st.error(f"Could not access the configured finance database: {exc}")
    st.stop()

try:
    with st.spinner("Checking local and stash database copies…", show_time=True):
        database_sync_result = sync_database_copies(LocalSettings(data_dir=DATA_DIR))
except (DatabaseSyncError, DatabaseBusyError, OSError, ValueError) as exc:
    st.error(f"Database sync needs attention: {exc}")
    st.stop()
if database_sync_result.action == "remote_to_local":
    st.cache_data.clear()
AUTH_SESSION_KEY = "finance_authenticated_fingerprint"
AUTH_USERNAME_KEY = "finance_authenticated_username"
DATE_RANGE_KEY = "finance_date_range"
DATE_BOUNDS_KEY = "finance_date_bounds"
AUTH_ERROR_KEY = "finance_auth_error"
CREATE_USERNAME_KEY = "finance_create_username"
CREATE_PIN_KEY = "finance_create_password"
CREATE_CONFIRM_KEY = "finance_create_confirm"
LOGIN_USERNAME_KEY = "finance_login_username"
LOGIN_PIN_KEY = "finance_login_password"
CHANGE_OLD_PASSWORD_KEY = "finance_change_old_password"
CHANGE_NEW_PASSWORD_KEY = "finance_change_new_password"
CHANGE_CONFIRM_PASSWORD_KEY = "finance_change_confirm_password"
CHANGE_PASSWORD_ERROR_KEY = "finance_change_password_error"
CHANGE_PASSWORD_MESSAGE_KEY = "finance_change_password_message"
ACCOUNT_NAME_KEY = "finance_account_name"
CATEGORY_DRILLDOWN_KEY = "finance_selected_category"
CATEGORY_CHART_PREFIX = "finance_category_chart"
CATEGORY_CHART_RESET_KEY = "finance_category_chart_reset"
CATEGORY_CHART_CONTEXT_KEY = "finance_category_chart_context"
CATEGORY_CHART_LAST_INDICES_KEY = "finance_category_chart_last_indices"
CATEGORY_EDITOR_VERSION_KEY = "finance_category_editor_version"
CATEGORY_FLASH_KEY = "finance_category_flash"
CATEGORY_NEW_OPTION = "__new_category__"
CATEGORY_NEW_NAME_KEY = "finance_category_new_name"
TRANSACTION_COLUMNS = [
    "transaction_id",
    "source_record_id",
    "transaction_date",
    "account_id",
    "description",
    "counterparty",
    "category_id",
    "transaction_type",
    "amount",
    "signed_amount",
    "currency",
    "source_system",
]
TRANSACTION_DISPLAY_COLUMNS = [
    "transaction_date",
    "account_id",
    "description",
    "counterparty",
    "category_id",
    "transaction_type",
    "amount",
    "signed_amount",
    "currency",
    "source_system",
]
IMPORT_COLUMNS = [
    "completed_at",
    "file_name",
    "status",
    "parser",
    "transaction_count",
    "error_code",
    "error_message",
    "processing_seconds",
]


page_heading = st.empty()
page_heading.title("Personal Finance")


@st.cache_resource(show_spinner=False)
def _run_startup_sync(data_dir: str) -> dict:
    """Pull Drive data and sync the latest Up data once per dashboard process."""
    try:
        from scripts import up_bank
        from scripts.local_ingestion import LocalSettings

        return up_bank.sync_all_sources(LocalSettings(data_dir=Path(data_dir)))
    except Exception as exc:
        message = " ".join(str(exc).split())[:240] or "Startup sync failed."
        try:
            from scripts import up_bank

            up_bank.record_up_sync_error(Path(data_dir), message)
        except Exception:
            pass
        return {
            "drive_configured": False,
            "token_configured": False,
            "drive_pull": None,
            "up_sync": None,
            "errors": [message],
        }


with st.spinner(
    "Syncing your latest Up Bank and Google Drive data…", show_time=True
):
    startup_sync = _run_startup_sync(str(DATA_DIR))

try:
    post_startup_sync_result = sync_database_copies(LocalSettings(data_dir=DATA_DIR))
except (DatabaseSyncError, DatabaseBusyError, OSError, ValueError) as exc:
    st.error(f"Database sync needs attention: {exc}")
    st.stop()
if post_startup_sync_result.action == "remote_to_local":
    st.cache_data.clear()
if post_startup_sync_result.action != "in_sync":
    database_sync_result = post_startup_sync_result


def _clear_signed_in_account() -> None:
    st.session_state.pop(AUTH_SESSION_KEY, None)
    st.session_state.pop(AUTH_USERNAME_KEY, None)


def _signed_in_account(store: AccountStore) -> Account | None:
    username = st.session_state.get(AUTH_USERNAME_KEY)
    fingerprint = st.session_state.get(AUTH_SESSION_KEY)
    if not isinstance(username, str) or not username or not isinstance(fingerprint, str):
        _clear_signed_in_account()
        return None
    current = store.load(username)
    if current is not None and fingerprint == current.fingerprint:
        return current
    _clear_signed_in_account()
    return None


def _clear_auth_form_state() -> None:
    for key in (
        AUTH_ERROR_KEY,
        CREATE_USERNAME_KEY,
        CREATE_PIN_KEY,
        CREATE_CONFIRM_KEY,
        LOGIN_USERNAME_KEY,
        LOGIN_PIN_KEY,
    ):
        st.session_state.pop(key, None)


def _remember_signed_in(account: Account) -> None:
    st.session_state[AUTH_SESSION_KEY] = account.fingerprint
    st.session_state[AUTH_USERNAME_KEY] = account.username
    _clear_auth_form_state()


def _reset_date_range_to_default() -> None:
    st.session_state[DATE_RANGE_KEY] = preset_range("last_week")
    st.session_state.pop(DATE_BOUNDS_KEY, None)


def _on_create_account() -> None:
    store = AccountStore(DATA_DIR, database_path=DATABASE_PATH)
    username = st.session_state.get(CREATE_USERNAME_KEY, "")
    password = st.session_state.get(CREATE_PIN_KEY, "")
    confirm = st.session_state.get(CREATE_CONFIRM_KEY, "")
    if password != confirm:
        st.session_state[AUTH_ERROR_KEY] = "The passwords don't match. Try again."
        return
    try:
        account = store.create(username, password)
    except AccountError as exc:
        st.session_state[AUTH_ERROR_KEY] = exc.message
        return
    _remember_signed_in(account)
    _reset_date_range_to_default()


def _on_login() -> None:
    store = AccountStore(DATA_DIR, database_path=DATABASE_PATH)
    username = st.session_state.get(LOGIN_USERNAME_KEY, "")
    password = st.session_state.get(LOGIN_PIN_KEY, "")
    if store.authenticate(username, password):
        account = store.load(username)
        if account is not None:
            _remember_signed_in(account)
            _reset_date_range_to_default()
            return
    st.session_state[AUTH_ERROR_KEY] = "Incorrect username or password."


def _on_change_password() -> None:
    store = AccountStore(DATA_DIR, database_path=DATABASE_PATH)
    old_password = st.session_state.get(CHANGE_OLD_PASSWORD_KEY, "")
    new_password = st.session_state.get(CHANGE_NEW_PASSWORD_KEY, "")
    confirm = st.session_state.get(CHANGE_CONFIRM_PASSWORD_KEY, "")
    st.session_state.pop(CHANGE_PASSWORD_MESSAGE_KEY, None)
    if new_password != confirm:
        st.session_state[CHANGE_PASSWORD_ERROR_KEY] = "The passwords don't match."
        return
    try:
        updated = store.change_password(account.username, old_password, new_password)
    except AccountError as exc:
        st.session_state[CHANGE_PASSWORD_ERROR_KEY] = exc.message
        return
    st.session_state.pop(CHANGE_PASSWORD_ERROR_KEY, None)
    st.session_state[CHANGE_PASSWORD_MESSAGE_KEY] = "Password updated. Other devices will need to sign in again."
    _remember_signed_in(updated)


def _on_log_out() -> None:
    _clear_signed_in_account()
    _clear_auth_form_state()


def _apply_date_range(start: date, end: date) -> None:
    st.session_state[DATE_RANGE_KEY] = (start, end)


def _clear_category_drilldown() -> None:
    st.session_state.pop(CATEGORY_DRILLDOWN_KEY, None)
    try:
        reset_count = int(st.session_state.get(CATEGORY_CHART_RESET_KEY, 0) or 0)
    except (TypeError, ValueError):
        reset_count = 0
    st.session_state[CATEGORY_CHART_RESET_KEY] = reset_count + 1


def _category_chart_key(filter_signature: tuple, reset_count: int) -> str:
    digest = hashlib.sha256(repr(filter_signature).encode("utf-8")).hexdigest()[:12]
    return f"{CATEGORY_CHART_PREFIX}_{digest}_{reset_count}"


def _selected_chart_indices(event: object) -> list[int]:
    try:
        selection = event["selection"]  # type: ignore[index]
        groups = selection["selected"]  # type: ignore[index]
    except (KeyError, TypeError):
        return []
    if not isinstance(groups, (list, tuple)):
        return []
    indices: set[int] = set()
    for group in groups:
        try:
            raw_indices = group["data_indices"]  # type: ignore[index]
        except (KeyError, TypeError):
            continue
        if not isinstance(raw_indices, (list, tuple)):
            continue
        for value in raw_indices:
            if isinstance(value, int) and not isinstance(value, bool):
                indices.add(value)
    return sorted(indices)


def _up_bank_status_text(data_dir: Path) -> str | None:
    state_path = data_dir / "up_sync_state.json"
    token_present = (
        bool(os.environ.get("UP_API_TOKEN", "").strip())
        or bool(os.environ.get("UP_API_TOKEN_FILE", "").strip())
        or (data_dir / "up_api_token").is_file()
    )
    if not state_path.is_file() and not token_present:
        return None
    state: dict = {}
    if state_path.is_file():
        try:
            loaded = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            loaded = {}
        if isinstance(loaded, dict):
            state = loaded
    parts: list[str] = []
    last_sync = state.get("last_sync_at")
    if isinstance(last_sync, str) and last_sync:
        try:
            synced_at = datetime.fromisoformat(last_sync.replace("Z", "+00:00"))
        except ValueError:
            synced_at = None
        if synced_at is not None:
            if synced_at.tzinfo is not None:
                synced_at = synced_at.astimezone()
            parts.append(f"Up Bank synced {synced_at.strftime('%d %b %Y %H:%M')}")
    if not parts and token_present:
        parts.append("Up Bank token configured; waiting for first sync")
    last_error = state.get("last_error")
    if isinstance(last_error, str) and last_error.strip():
        parts.append(f"Up Bank error: {last_error.strip()[:160]}")
    return " | ".join(parts) if parts else None


def _render_auth_gate(store: AccountStore) -> Account | None:
    signed_in = _signed_in_account(store)
    if signed_in is not None:
        return signed_in
    current = store.load()
    error = st.session_state.get(AUTH_ERROR_KEY)

    if current is None:
        st.subheader("Create your account")
        st.write(
            "Create the shared account once. Its username and password work on any "
            "desktop that syncs with the stash database and in the Android app."
        )
        with st.form("create_account"):
            st.text_input(
                "Username",
                max_chars=32,
                placeholder="e.g. alex",
                key=CREATE_USERNAME_KEY,
            )
            st.text_input(
                "Password (12 characters or more)",
                type="password",
                max_chars=128,
                key=CREATE_PIN_KEY,
            )
            st.text_input("Confirm password", type="password", max_chars=128, key=CREATE_CONFIRM_KEY)
            st.form_submit_button("Create account", type="primary", on_click=_on_create_account)
        if error:
            st.error(error)
        st.caption(
            "Your existing transactions stay as they are. The password hash and stable "
            "user ID are stored in the synchronized finance database."
        )
    else:
        st.subheader("Log in")
        st.write(
            "Welcome back. Enter your username and password to open the dashboard."
        )
        with st.form("login"):
            st.text_input("Username", max_chars=32, key=LOGIN_USERNAME_KEY)
            st.text_input("Password", type="password", max_chars=128, key=LOGIN_PIN_KEY)
            st.form_submit_button("Log in", type="primary", on_click=_on_login)
        if error:
            st.error(error)
        st.caption("Your account is shared with other desktops after the next database sync.")
    return None


account_store = AccountStore(DATA_DIR, database_path=DATABASE_PATH)
account = _render_auth_gate(account_store)
if account is None:
    st.stop()

if not DATABASE_PATH.exists() and not google_drive.drive_is_configured(DATA_DIR):
    st.info(f"No database exists yet. Run setup and drop a CSV or PDF into: {DATA_DIR / 'accounts'}")
    st.stop()


def _empty_frame(columns: list[str]) -> pd.DataFrame:
    return pd.DataFrame(columns=columns)


def _normalise_transactions(frame: pd.DataFrame | None) -> pd.DataFrame:
    if frame is None or frame.empty:
        return _empty_frame(TRANSACTION_COLUMNS)
    normalised = frame.copy()
    for column in TRANSACTION_COLUMNS:
        if column not in normalised.columns:
            normalised[column] = None
    normalised = normalised[TRANSACTION_COLUMNS].copy()
    normalised["transaction_date"] = pd.to_datetime(
        normalised["transaction_date"], errors="coerce"
    ).dt.date
    normalised["amount"] = pd.to_numeric(
        normalised["amount"], errors="coerce"
    ).fillna(0.0)
    normalised["signed_amount"] = pd.to_numeric(
        normalised["signed_amount"], errors="coerce"
    ).fillna(0.0)
    return normalised


def _transactions_from_up_snapshot(
    snapshot: dict,
    *,
    local_up_ids: dict[str, str] | None = None,
    local_up_overrides: dict[str, str] | None = None,
) -> pd.DataFrame:
    records = snapshot.get("transactions") if isinstance(snapshot, dict) else None
    if not isinstance(records, list) or not records:
        return _empty_frame(TRANSACTION_COLUMNS)
    rows = [record for record in records if isinstance(record, dict)]
    if not rows:
        return _empty_frame(TRANSACTION_COLUMNS)
    frame = pd.DataFrame(rows)
    if "signed_amount" not in frame.columns:
        amounts = pd.to_numeric(frame.get("amount"), errors="coerce").fillna(0.0)
        transaction_types = frame.get("transaction_type")
        if transaction_types is None:
            transaction_types = pd.Series("", index=frame.index)
        frame["signed_amount"] = amounts.where(
            transaction_types == "income",
            -amounts.where(transaction_types == "expense", 0.0),
        )
    local_up_ids = local_up_ids or {}
    local_up_overrides = local_up_overrides or {}
    snapshot_vendor_overrides: dict[str, str] = {}
    raw_vendor_overrides = snapshot.get("vendor_category_overrides")
    if isinstance(raw_vendor_overrides, list):
        for item in raw_vendor_overrides:
            if not isinstance(item, dict):
                continue
            vendor_key = item.get("vendor_key")
            category_id = item.get("category_id")
            if (
                isinstance(vendor_key, str)
                and vendor_key.strip()
                and isinstance(category_id, str)
                and category_id.strip()
            ):
                snapshot_vendor_overrides[vendor_key.strip().lower()] = (
                    category_id.strip().lower()
                )
    if "source_record_id" not in frame.columns:
        frame["source_record_id"] = None

    def row_vendor_key(row: pd.Series) -> str | None:
        for column in ("counterparty", "description"):
            value = row.get(column)
            if value is not None and pd.notna(value):
                text = str(value).strip().lower()
                if text:
                    return text
        return None

    def effective_category(row: pd.Series):
        record_id = row.get("source_record_id")
        record_key = str(record_id) if record_id is not None and pd.notna(record_id) else ""
        if record_key in local_up_overrides:
            return local_up_overrides[record_key]
        remote_override = row.get("category_override")
        if isinstance(remote_override, str) and remote_override.strip():
            return remote_override.strip().lower()
        vendor_key = row_vendor_key(row)
        if vendor_key is not None and vendor_key in snapshot_vendor_overrides:
            return snapshot_vendor_overrides[vendor_key]
        return row.get("category_id")

    frame["category_id"] = frame.apply(effective_category, axis=1)
    if local_up_ids:
        frame["transaction_id"] = [
            local_up_ids.get(
                str(record_id) if record_id is not None and pd.notna(record_id) else "",
                transaction_id,
            )
            for record_id, transaction_id in zip(
                frame["source_record_id"],
                frame["transaction_id"] if "transaction_id" in frame.columns else [None] * len(frame),
            )
        ]
    return _normalise_transactions(frame)


def _category_options(transactions: pd.DataFrame, data_dir: Path) -> list[str]:
    categories: set[str] = {
        str(value).strip().lower()
        for value in transactions.get("category_id", pd.Series(dtype=object)).dropna()
        if str(value).strip()
    }
    for rule in DEFAULT_CATEGORY_RULES["rules"]:
        category_id = rule.get("category_id")
        if isinstance(category_id, str) and category_id.strip():
            categories.add(category_id.strip().lower())
    try:
        matcher = load_category_matcher(data_dir / "category_rules.json")
    except (OSError, ValueError):
        pass
    else:
        categories.update(rule.category_id for rule in matcher.rules)
    categories.update({"transfers", "other_income", "uncategorized"})
    return sorted(categories)


def _category_editor_key(
    category: str, transaction_ids: list[str], version: int
) -> str:
    digest = hashlib.sha256("\n".join(transaction_ids).encode("utf-8")).hexdigest()[:12]
    return f"finance_category_editor_v2_{category}_{digest}_{version}"


def _save_category_changes(changes: list[tuple[str, str]]) -> tuple[int, str | None]:
    settings = LocalSettings(data_dir=DATA_DIR)
    sync_database_copies(settings)
    changed = 0
    drive_warning: str | None = None
    with exclusive_file_lock(
        DATA_DIR / up_bank.UP_SYNC_LOCK_FILE_NAME,
        timeout=up_bank.UP_SYNC_LOCK_TIMEOUT_SECONDS,
    ):
        changed = LocalDatabase(settings).set_category_overrides(changes)
        if google_drive.drive_is_configured(DATA_DIR):
            try:
                result = up_bank.push_up_snapshot(settings)
                if result is None:
                    raise RuntimeError("Google Drive is not configured.")
            except Exception as exc:
                message = " ".join(str(exc).split())[:240] or "Google Drive sync failed."
                drive_warning = message
    try:
        sync_database_copies(settings)
    except (DatabaseSyncError, DatabaseBusyError, OSError, ValueError) as exc:
        message = " ".join(str(exc).split())[:240] or "Database sync needs attention."
        drive_warning = "; ".join(value for value in (drive_warning, message) if value)
    try:
        from scripts.sheets_export import export_if_configured

        export_if_configured(DATA_DIR)
    except Exception:
        pass
    return changed, drive_warning


def _filter_values_from_transactions(transactions: pd.DataFrame):
    if transactions.empty:
        return None, None, [], []
    dates = pd.to_datetime(transactions["transaction_date"], errors="coerce").dropna()
    min_date = dates.min().date() if not dates.empty else None
    max_date = dates.max().date() if not dates.empty else None
    accounts = sorted(
        {
            str(value)
            for value in transactions["account_id"].dropna().tolist()
            if str(value).strip()
        }
    )
    currencies = sorted(
        {
            str(value)
            for value in transactions["currency"].dropna().tolist()
            if str(value).strip()
        }
    )
    return min_date, max_date, accounts, currencies


@st.cache_data(ttl=5)
def load_dashboard_data(database_path: str, data_dir: str):
    transactions = _empty_frame(TRANSACTION_COLUMNS)
    imports = _empty_frame(IMPORT_COLUMNS)
    local_up_ids: dict[str, str] = {}
    local_up_overrides: dict[str, str] = {}
    database = Path(database_path)
    if database.exists():
        with open_database(database, read_only=True) as connection:
            transactions = connection.execute(
                """
                SELECT
                  transaction_id, source_record_id, transaction_date, account_id,
                  description, counterparty, category_id, transaction_type, amount,
                  signed_amount, currency, source_system
                FROM v_transactions
                ORDER BY transaction_date DESC, loaded_at DESC
                """
            ).fetchdf()
            try:
                up_rows = connection.execute(
                    f"""
                    SELECT t.source_record_id, t.transaction_id,
                           COALESCE(o.category_id, vco.category_id)
                    FROM transactions t
                    LEFT JOIN transaction_category_overrides o
                      ON o.transaction_id = t.transaction_id
                    LEFT JOIN vendor_category_overrides vco
                      ON vco.household_id = t.household_id
                     AND vco.vendor_key = {vendor_key_sql("t")}
                    WHERE t.source_system = ? AND t.source_record_id IS NOT NULL
                    """,
                    [UP_SOURCE_SYSTEM],
                ).fetchall()
            except duckdb.Error:
                up_rows = connection.execute(
                    """
                    SELECT source_record_id, transaction_id, NULL
                    FROM transactions
                    WHERE source_system = ? AND source_record_id IS NOT NULL
                    """,
                    [UP_SOURCE_SYSTEM],
                ).fetchall()
            for source_record_id, transaction_id, override_category in up_rows:
                record_key = str(source_record_id)
                local_up_ids[record_key] = str(transaction_id)
                if override_category is not None and str(override_category).strip():
                    local_up_overrides[record_key] = str(override_category).strip().lower()
            imports = connection.execute(
                """
                SELECT
                  completed_at, file_name, status, parser, transaction_count,
                  error_code, error_message, processing_seconds
                FROM mart_ingestion_status
                ORDER BY completed_at DESC
                LIMIT 500
                """
            ).fetchdf()
        transactions = _normalise_transactions(transactions)
    if imports is None or imports.empty:
        imports = _empty_frame(IMPORT_COLUMNS)
    else:
        for column in IMPORT_COLUMNS:
            if column not in imports.columns:
                imports[column] = None
        imports = imports[IMPORT_COLUMNS]

    drive_status = {"mode": "local", "message": None, "updated_at": None}
    data_dir_path = Path(data_dir)
    if google_drive.drive_is_configured(data_dir_path):
        try:
            snapshot = google_drive.download_up_snapshot(data_dir_path)
        except Exception as exc:
            message = " ".join(str(exc).split()) or "Google Drive request failed."
            drive_status = {
                "mode": "local-fallback",
                "message": message[:240],
                "updated_at": None,
            }
        else:
            if snapshot is None:
                drive_status = {
                    "mode": "local-fallback",
                    "message": "No Up data snapshot exists in Google Drive yet.",
                    "updated_at": None,
                }
            else:
                remote_up = _transactions_from_up_snapshot(
                    snapshot,
                    local_up_ids=local_up_ids,
                    local_up_overrides=local_up_overrides,
                )
                if transactions.empty:
                    local_non_up = transactions
                else:
                    local_non_up = transactions[
                        transactions["source_system"].astype(str) != UP_SOURCE_SYSTEM
                    ]
                if local_non_up.empty and remote_up.empty:
                    transactions = _empty_frame(TRANSACTION_COLUMNS)
                else:
                    transactions = _normalise_transactions(
                        pd.concat([local_non_up, remote_up], ignore_index=True)
                    )
                updated_at = snapshot.get("updated_at")
                drive_status = {
                    "mode": "drive",
                    "message": None,
                    "updated_at": updated_at if isinstance(updated_at, str) else None,
                }
    filter_values = _filter_values_from_transactions(transactions)
    return filter_values, transactions, imports, drive_status


try:
    with st.spinner(
        "Loading transactions and dashboard totals…", show_time=True
    ):
        filter_values, all_transactions, imports, drive_status = load_dashboard_data(
            str(DATABASE_PATH), str(DATA_DIR)
        )
except (duckdb.Error, DatabaseBusyError) as exc:
    if isinstance(exc, DatabaseBusyError) or "lock" in str(exc).lower():
        st.warning("The database is briefly busy processing a file. Refresh in a few seconds.")
    else:
        st.warning(f"Could not read the database. Refresh in a few seconds. ({exc})")
    st.stop()

min_date, max_date, accounts, currencies = filter_values
accounts = list(accounts or [])
currencies = list(currencies or [])

with st.sidebar:
    st.caption(f"Signed in as **{account.username}**")
    st.button("Log out", on_click=_on_log_out)
    with st.expander("Change password"):
        st.text_input("Current password", type="password", key=CHANGE_OLD_PASSWORD_KEY)
        st.text_input("New password (12+ characters)", type="password", max_chars=128, key=CHANGE_NEW_PASSWORD_KEY)
        st.text_input("Confirm new password", type="password", max_chars=128, key=CHANGE_CONFIRM_PASSWORD_KEY)
        st.button("Update password", on_click=_on_change_password)
        if st.session_state.get(CHANGE_PASSWORD_ERROR_KEY):
            st.error(st.session_state[CHANGE_PASSWORD_ERROR_KEY])
        if st.session_state.get(CHANGE_PASSWORD_MESSAGE_KEY):
            st.success(st.session_state[CHANGE_PASSWORD_MESSAGE_KEY])
    if database_sync_result.action == "remote_unavailable":
        st.warning(
            "Stash database disk unavailable. Using the local copy; changes will sync "
            "when the disk is available."
        )
    elif database_sync_result.action == "local_to_remote":
        st.caption("Local database changes synced to the stash disk.")
    elif database_sync_result.action == "remote_to_local":
        st.caption("Loaded the newer database copy from the stash disk.")
    elif database_sync_result.action == "merged":
        st.caption("Merged independent changes from this computer and the stash database.")
    up_bank_status = _up_bank_status_text(DATA_DIR)
    if up_bank_status:
        st.caption(up_bank_status)
    if drive_status.get("mode") == "drive":
        uploaded_at = drive_status.get("updated_at")
        if isinstance(uploaded_at, str) and uploaded_at:
            try:
                parsed = datetime.fromisoformat(uploaded_at.replace("Z", "+00:00"))
            except ValueError:
                parsed = None
            if parsed is not None:
                if parsed.tzinfo is not None:
                    parsed = parsed.astimezone()
                st.caption(
                    f"Up data source: **Google Drive** (snapshot {parsed.strftime('%d %b %Y %H:%M')})"
                )
            else:
                st.caption("Up data source: **Google Drive**")
        else:
            st.caption("Up data source: **Google Drive**")
    elif drive_status.get("mode") == "local-fallback":
        st.warning(
            "Google Drive Up data unavailable; showing local Up data. "
            f"{drive_status.get('message') or ''}".strip()
        )
    st.divider()
    st.header("Filters")
    selected_account = st.selectbox("Account", ["All", *accounts])
    selected_currency = st.selectbox("Currency", currencies or ["AUD"])
    if min_date and max_date:
        bounds = (min_date, max_date)
        previous_bounds = st.session_state.get(DATE_BOUNDS_KEY)
        current_range = st.session_state.get(DATE_RANGE_KEY)
        if current_range is None:
            st.session_state[DATE_RANGE_KEY] = preset_range("last_week")
        elif previous_bounds is not None and current_range == previous_bounds:
            st.session_state[DATE_RANGE_KEY] = bounds
        st.session_state[DATE_BOUNDS_KEY] = bounds
        selected_dates = st.date_input("Transaction dates", key=DATE_RANGE_KEY)

        st.caption("Quick ranges (rolling windows and previous calendar periods)")
        preset_columns = st.columns(2)
        for index, key in enumerate(DATE_PRESETS):
            label = DATE_PRESETS[key][0]
            start, end = preset_range(key)
            column = preset_columns[index % 2]
            column.button(
                label,
                key=f"date_preset_{key}",
                use_container_width=True,
                on_click=_apply_date_range,
                args=(start, end),
            )
        st.button(
            "All dates",
            key="date_preset_all",
            use_container_width=True,
            on_click=_apply_date_range,
            args=bounds,
        )
    else:
        selected_dates = ()
    if st.button("Refresh now"):
        st.cache_data.clear()
        st.rerun()

filtered = all_transactions.copy()
if selected_currency:
    filtered = filtered[filtered["currency"] == selected_currency]
if selected_account != "All":
    filtered = filtered[filtered["account_id"] == selected_account]
if isinstance(selected_dates, (tuple, list)) and len(selected_dates) == 2:
    start_date, end_date = sorted(selected_dates)
    if isinstance(start_date, date) and isinstance(end_date, date):
        if start_date == end_date:
            heading_range = start_date.strftime("%d %b %Y")
        else:
            heading_range = (
                f"{start_date.strftime('%d %b %Y')} – "
                f"{end_date.strftime('%d %b %Y')}"
            )
        page_heading.title(f"Personal Finance · {heading_range}")
    dates = pd.to_datetime(filtered["transaction_date"], errors="coerce").dt.date
    filtered = filtered[(dates >= start_date) & (dates <= end_date)]

overview_tab, transactions_tab, imports_tab, accounts_tab = st.tabs(
    ["Overview", "Transactions", "Imports", "Accounts"]
)

with overview_tab:
    flash = st.session_state.pop(CATEGORY_FLASH_KEY, None)
    if isinstance(flash, tuple) and len(flash) == 2:
        flash_kind, flash_message = flash
        if flash_kind == "error":
            st.error(flash_message)
        elif flash_kind == "warning":
            st.warning(flash_message)
        else:
            st.success(flash_message)

    income = filtered.loc[filtered["transaction_type"] == "income", "amount"].sum()
    expenses = filtered.loc[filtered["transaction_type"] == "expense", "amount"].sum()
    net = income - expenses
    col1, col2, col3, col4 = st.columns(4)
    col1.metric("Income", f"{selected_currency} {income:,.2f}")
    col2.metric("Expenses", f"{selected_currency} {expenses:,.2f}")
    col3.metric("Net cash flow", f"{selected_currency} {net:,.2f}")
    col4.metric("Transactions", f"{len(filtered):,}")

    if filtered.empty:
        if all_transactions.empty:
            st.info(
                f"Drop a bank CSV or PDF into {DATA_DIR / 'accounts'} to populate the dashboard."
            )
        else:
            st.info("No transactions match the selected filters.")
    else:
        chart_data = filtered.copy()
        chart_data["month"] = pd.to_datetime(chart_data["transaction_date"]).dt.to_period("M").dt.to_timestamp()
        chart_data["income"] = chart_data["amount"].where(chart_data["transaction_type"] == "income", 0)
        chart_data["expenses"] = chart_data["amount"].where(chart_data["transaction_type"] == "expense", 0)
        monthly = chart_data.groupby("month", as_index=True)[["income", "expenses"]].sum()
        st.subheader("Monthly cash flow")
        st.bar_chart(monthly)

        expense_transactions = filtered[filtered["transaction_type"] == "expense"]
        category_totals = (
            expense_transactions.groupby("category_id", as_index=True)["amount"]
            .sum()
            .sort_values(ascending=False)
        )
        st.subheader("Spending by category")
        if category_totals.empty:
            st.info("No spending transactions match these filters.")
        else:
            top_categories = category_totals.head(15)
            category_chart_data = top_categories.rename_axis("category_id").reset_index(
                name="amount"
            )
            category_chart_data["category_id"] = category_chart_data["category_id"].astype(str)
            category_chart_data["amount"] = pd.to_numeric(
                category_chart_data["amount"], errors="coerce"
            ).fillna(0.0)
            category_options = category_chart_data["category_id"].tolist()
            try:
                reset_count = int(st.session_state.get(CATEGORY_CHART_RESET_KEY, 0) or 0)
            except (TypeError, ValueError):
                reset_count = 0
            filter_signature = (
                selected_account,
                selected_currency,
                tuple(selected_dates) if isinstance(selected_dates, (tuple, list)) else (),
                tuple(category_options),
            )
            chart_key = _category_chart_key(filter_signature, reset_count)
            chart_height = max(220, min(520, 60 + 28 * len(category_chart_data)))
            category_chart = {
                "dataset": {"source": category_chart_data},
                "grid": {"containLabel": True},
                "tooltip": {"trigger": "item"},
                "xAxis": {"type": "value"},
                "yAxis": {
                    "type": "category",
                    "inverse": True,
                    "axisLabel": {"interval": 0},
                },
                "series": [
                    {
                        "name": "Spending",
                        "type": "bar",
                        "selectedMode": "single",
                        "encode": {"x": "amount", "y": "category_id"},
                    }
                ],
            }
            event = st.echarts_chart(
                category_chart,
                key=chart_key,
                on_select="rerun",
                height=chart_height,
                alt="Spending by category, highest first",
            )
            selected_indices = _selected_chart_indices(event)
            previous_chart_key = st.session_state.get(CATEGORY_CHART_CONTEXT_KEY)
            previous_indices = st.session_state.get(CATEGORY_CHART_LAST_INDICES_KEY, [])
            if not isinstance(previous_indices, list):
                previous_indices = []
            selected_category = st.session_state.get(CATEGORY_DRILLDOWN_KEY)
            if previous_chart_key == chart_key and selected_indices != previous_indices:
                if selected_indices and 0 <= selected_indices[0] < len(category_chart_data):
                    selected_category = str(
                        category_chart_data.iloc[selected_indices[0]]["category_id"]
                    )
                else:
                    selected_category = None
            if selected_category not in category_options:
                selected_category = None
            if selected_category is None:
                st.session_state.pop(CATEGORY_DRILLDOWN_KEY, None)
            else:
                st.session_state[CATEGORY_DRILLDOWN_KEY] = selected_category
            st.session_state[CATEGORY_CHART_CONTEXT_KEY] = chart_key
            st.session_state[CATEGORY_CHART_LAST_INDICES_KEY] = selected_indices

            if selected_category is None:
                st.caption("Click a bar to see its transactions. Double-click the chart to clear.")
            else:
                category_transactions = expense_transactions[
                    expense_transactions["category_id"] == selected_category
                ]
                category_total = category_transactions["amount"].sum()
                details_col, clear_col = st.columns([4, 1])
                details_col.caption(
                    f"{len(category_transactions):,} transaction(s) in **{selected_category}** "
                    f"totaling {selected_currency} {category_total:,.2f}"
                )
                clear_col.button(
                    "Clear selection",
                    key="clear_category_selection",
                    use_container_width=True,
                    on_click=_clear_category_drilldown,
                )
                st.caption(
                    "Changing a category updates every current and future transaction "
                    "with the same vendor. Choose a category below, or choose "
                    "New category… to create one (for example Pet Care is saved as "
                    "pet_care). Vendor matching uses the counterparty, or the exact "
                    "description when no counterparty is listed."
                )
                reassign_options = _category_options(all_transactions, DATA_DIR)
                if selected_category not in reassign_options:
                    reassign_options = sorted([*reassign_options, selected_category])
                editor_columns = [
                    "transaction_date",
                    "account_id",
                    "description",
                    "counterparty",
                    "category_id",
                    "amount",
                    "currency",
                ]
                editor_data = category_transactions[editor_columns].reset_index(drop=True)
                transaction_ids = (
                    category_transactions["transaction_id"].astype(str).tolist()
                )
                try:
                    editor_version = int(
                        st.session_state.get(CATEGORY_EDITOR_VERSION_KEY, 0) or 0
                    )
                except (TypeError, ValueError):
                    editor_version = 0
                editor_key = _category_editor_key(
                    selected_category, transaction_ids, editor_version
                )
                with st.container(key=CATEGORY_DRILLDOWN_CONTAINER_KEY):
                    edited_data = st.data_editor(
                        editor_data,
                        key=editor_key,
                        hide_index=True,
                        disabled=[column for column in editor_columns if column != "category_id"],
                        column_config={
                            "category_id": st.column_config.SelectboxColumn(
                                "Category",
                                options=[*reassign_options, CATEGORY_NEW_OPTION],
                                required=True,
                                format_func=lambda value: (
                                    "New category…"
                                    if value == CATEGORY_NEW_OPTION
                                    else str(value)
                                ),
                                help=(
                                    "Choose a category, or choose New category… to create "
                                    "one for this vendor's transactions."
                                ),
                            )
                        },
                        num_rows="fixed",
                    )
                    st.html(
                        category_selection_summary_html(selected_currency),
                        unsafe_allow_javascript=True,
                    )
                changes: list[tuple[str, str]] = []
                pending_new_positions: list[int] = []
                invalid_message: str | None = None
                if isinstance(edited_data, pd.DataFrame):
                    for position in range(min(len(editor_data), len(edited_data))):
                        raw_new = edited_data.iloc[position].get("category_id")
                        if not pd.notna(raw_new):
                            continue
                        raw_text = str(raw_new).strip()
                        if not raw_text:
                            continue
                        original_category = (
                            str(editor_data.iloc[position]["category_id"]).strip().lower()
                        )
                        if raw_text == CATEGORY_NEW_OPTION:
                            pending_new_positions.append(position)
                            continue
                        try:
                            new_category = slugify_category_id(raw_text)
                        except ValueError as exc:
                            invalid_message = str(exc)
                            break
                        if new_category != original_category:
                            changes.append((transaction_ids[position], new_category))
                if invalid_message is not None:
                    st.session_state[CATEGORY_FLASH_KEY] = (
                        "error",
                        f"Could not update category: {invalid_message}",
                    )
                    st.session_state[CATEGORY_EDITOR_VERSION_KEY] = editor_version + 1
                    st.cache_data.clear()
                    st.rerun()

                ready_to_save = True
                if pending_new_positions:
                    pending_transaction_ids = [
                        transaction_ids[position] for position in pending_new_positions
                    ]
                    st.markdown("**New category**")
                    st.caption(
                        "Enter a name to create it and assign it to the selected "
                        "transaction(s). It will also apply to every current and future "
                        "transaction from the same vendor. Pet Care is saved as pet_care."
                    )
                    suffix = f"{editor_key}_{pending_new_positions[0]}"
                    with st.form(f"finance_new_category_form_{suffix}"):
                        new_category_name = st.text_input(
                            "New category name",
                            key=f"{CATEGORY_NEW_NAME_KEY}_{suffix}",
                            placeholder="e.g. Pet Care",
                        )
                        create_new_category = st.form_submit_button(
                            "Create category and assign",
                            type="primary",
                        )
                    ready_to_save = False
                    if create_new_category:
                        try:
                            new_category = slugify_category_id(new_category_name)
                        except ValueError as exc:
                            st.error(f"Could not create category: {exc}")
                        else:
                            changes.extend(
                                (transaction_id, new_category)
                                for transaction_id in pending_transaction_ids
                            )
                            ready_to_save = True
                if changes and ready_to_save:
                    try:
                        with st.spinner(
                            "Saving category changes and syncing connected data…",
                            show_time=True,
                        ):
                            changed_count, drive_warning = _save_category_changes(
                                changes
                            )
                    except Exception as exc:
                        message = " ".join(str(exc).split())[:240] or "Could not save."
                        st.session_state[CATEGORY_FLASH_KEY] = (
                            "error",
                            f"Could not update category: {message}",
                        )
                    else:
                        noun = "transaction" if changed_count == 1 else "transactions"
                        if drive_warning:
                            st.session_state[CATEGORY_FLASH_KEY] = (
                                "warning",
                                f"Saved {changed_count} {noun} locally, but connected data "
                                f"sync needs attention: {drive_warning}",
                            )
                        else:
                            st.session_state[CATEGORY_FLASH_KEY] = (
                                "success",
                                f"Updated the category for {changed_count} {noun}.",
                            )
                    st.session_state[CATEGORY_EDITOR_VERSION_KEY] = editor_version + 1
                    st.cache_data.clear()
                    st.rerun()

with transactions_tab:
    st.dataframe(filtered[TRANSACTION_DISPLAY_COLUMNS], hide_index=True)

with imports_tab:
    processed_count = int((imports["status"] == "processed").sum()) if not imports.empty else 0
    review_count = int((imports["status"] == "needs_review").sum()) if not imports.empty else 0
    duplicate_count = int((imports["status"] == "duplicate").sum()) if not imports.empty else 0
    col1, col2, col3 = st.columns(3)
    col1.metric("Processed files", processed_count)
    col2.metric("Needs review", review_count)
    col3.metric("Duplicates skipped", duplicate_count)
    st.dataframe(imports, hide_index=True)

with accounts_tab:
    st.subheader("Add account")
    st.caption(
        "Adding an account creates its folder under local_data/accounts and records it in "
        "account_folders.json. Names become lowercase account IDs, for example "
        "Amex Platinum becomes amex_platinum."
    )
    with st.form("add_account"):
        new_account_name = st.text_input(
            "Account name",
            max_chars=80,
            placeholder="e.g. Amex Platinum",
            key=ACCOUNT_NAME_KEY,
        )
        add_account_clicked = st.form_submit_button("Add account", type="primary")
    if add_account_clicked:
        try:
            folder_name, newly_added = add_account_folder(
                new_account_name,
                accounts_dir=DATA_DIR / ACCOUNTS_DIR_NAME,
                skeleton_path=account_folders_path(),
            )
        except ValueError as exc:
            st.error(str(exc))
        else:
            folder_path = DATA_DIR / ACCOUNTS_DIR_NAME / folder_name
            if newly_added:
                st.success(f"Added account **{folder_name}**. Drop statements into {folder_path}.")
            else:
                st.info(f"Account **{folder_name}** is already listed. Folder: {folder_path}")

    st.subheader("Account folders")
    try:
        tracked_accounts = load_account_folders(account_folders_path())
    except ValueError as exc:
        tracked_accounts = ()
        st.warning(str(exc))
    if tracked_accounts:
        st.dataframe(
            pd.DataFrame({"Account folder": list(tracked_accounts)}),
            hide_index=True,
        )
    else:
        st.info("No account folders are listed yet. Add an account above.")
    st.caption(
        f"Folders are created under {DATA_DIR / ACCOUNTS_DIR_NAME} and listed in "
        f"{account_folders_path()}."
    )
