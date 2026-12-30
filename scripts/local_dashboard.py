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

from scripts import google_drive
from scripts.database_lock import DatabaseBusyError, open_database
from scripts.date_presets import DATE_PRESETS, preset_range
from scripts.local_accounts import Account, AccountError, AccountStore
from scripts.local_ingestion import (
    ACCOUNTS_DIR_NAME,
    account_folders_path,
    add_account_folder,
    load_account_folders,
)
from scripts.up_bank import UP_SOURCE_SYSTEM


DEFAULT_DATA_DIR = REPO_ROOT / "local_data"
DATA_DIR = Path(os.getenv("FINANCE_DATA_DIR", str(DEFAULT_DATA_DIR))).resolve()
DATABASE_PATH = DATA_DIR / "finance.duckdb"
AUTH_SESSION_KEY = "finance_authenticated_fingerprint"
DATE_RANGE_KEY = "finance_date_range"
DATE_BOUNDS_KEY = "finance_date_bounds"
AUTH_ERROR_KEY = "finance_auth_error"
CREATE_USERNAME_KEY = "finance_create_username"
CREATE_PIN_KEY = "finance_create_pin"
CREATE_CONFIRM_KEY = "finance_create_confirm"
LOGIN_USERNAME_KEY = "finance_login_username"
LOGIN_PIN_KEY = "finance_login_pin"
ACCOUNT_NAME_KEY = "finance_account_name"
CATEGORY_DRILLDOWN_KEY = "finance_selected_category"
CATEGORY_CHART_PREFIX = "finance_category_chart"
CATEGORY_CHART_RESET_KEY = "finance_category_chart_reset"
CATEGORY_CHART_CONTEXT_KEY = "finance_category_chart_context"
CATEGORY_CHART_LAST_INDICES_KEY = "finance_category_chart_last_indices"
TRANSACTION_COLUMNS = [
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


st.set_page_config(page_title="Personal Finance", page_icon="💰", layout="wide")
st.title("Personal Finance")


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


startup_sync = _run_startup_sync(str(DATA_DIR))


def _signed_in_account(store: AccountStore) -> Account | None:
    current = store.load()
    if current is None:
        st.session_state.pop(AUTH_SESSION_KEY, None)
        return None
    if st.session_state.get(AUTH_SESSION_KEY) == current.fingerprint:
        return current
    st.session_state.pop(AUTH_SESSION_KEY, None)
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
    _clear_auth_form_state()


def _on_create_account() -> None:
    store = AccountStore(DATA_DIR)
    username = st.session_state.get(CREATE_USERNAME_KEY, "")
    pin = st.session_state.get(CREATE_PIN_KEY, "")
    confirm = st.session_state.get(CREATE_CONFIRM_KEY, "")
    if pin != confirm:
        st.session_state[AUTH_ERROR_KEY] = "The PINs don't match. Try again."
        return
    try:
        account = store.create(username, pin)
    except AccountError as exc:
        st.session_state[AUTH_ERROR_KEY] = exc.message
        return
    _remember_signed_in(account)


def _on_login() -> None:
    store = AccountStore(DATA_DIR)
    username = st.session_state.get(LOGIN_USERNAME_KEY, "")
    pin = st.session_state.get(LOGIN_PIN_KEY, "")
    if store.authenticate(username, pin):
        account = store.load()
        if account is not None:
            _remember_signed_in(account)
            return
    st.session_state[AUTH_ERROR_KEY] = "Incorrect username or PIN."


def _on_log_out() -> None:
    st.session_state.pop(AUTH_SESSION_KEY, None)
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
            "Set one username and PIN for this desktop. Use the same username and PIN "
            "in the Android app to sync this household's data with your phone."
        )
        with st.form("create_account"):
            st.text_input(
                "Username",
                max_chars=32,
                placeholder="e.g. alex",
                key=CREATE_USERNAME_KEY,
            )
            st.text_input(
                "PIN (4 to 12 digits)",
                type="password",
                max_chars=12,
                key=CREATE_PIN_KEY,
            )
            st.text_input("Confirm PIN", type="password", max_chars=12, key=CREATE_CONFIRM_KEY)
            st.form_submit_button("Create account", type="primary", on_click=_on_create_account)
        if error:
            st.error(error)
        st.caption(
            "Your existing transactions stay exactly as they are. The PIN is stored only "
            "as a salted PBKDF2 hash in local_data/account.json."
        )
    else:
        st.subheader("Log in")
        st.write(
            f"Welcome back, **{current.username}**. Enter your username and PIN to open the dashboard."
        )
        with st.form("login"):
            st.text_input("Username", max_chars=32, key=LOGIN_USERNAME_KEY)
            st.text_input("PIN", type="password", max_chars=12, key=LOGIN_PIN_KEY)
            st.form_submit_button("Log in", type="primary", on_click=_on_login)
        if error:
            st.error(error)
        st.caption(
            "Forgot your PIN? Delete local_data/account.json on the desktop and create a new "
            "account here; the Android app must then sign in again with the new account."
        )
    return None


account_store = AccountStore(DATA_DIR)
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


def _transactions_from_up_snapshot(snapshot: dict) -> pd.DataFrame:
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
    return _normalise_transactions(frame)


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
    database = Path(database_path)
    if database.exists():
        with open_database(database, read_only=True) as connection:
            transactions = connection.execute(
                """
                SELECT
                  transaction_date, account_id, description, counterparty, category_id,
                  transaction_type, amount, signed_amount, currency, source_system
                FROM v_transactions
                ORDER BY transaction_date DESC, loaded_at DESC
                """
            ).fetchdf()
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
                remote_up = _transactions_from_up_snapshot(snapshot)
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
        if current_range is None or (
            previous_bounds is not None and current_range == previous_bounds
        ):
            st.session_state[DATE_RANGE_KEY] = bounds
        st.session_state[DATE_BOUNDS_KEY] = bounds
        selected_dates = st.date_input("Transaction dates", key=DATE_RANGE_KEY)

        st.caption("Quick ranges (rolling windows ending today)")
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
    dates = pd.to_datetime(filtered["transaction_date"], errors="coerce").dt.date
    filtered = filtered[(dates >= start_date) & (dates <= end_date)]

overview_tab, transactions_tab, imports_tab, accounts_tab = st.tabs(
    ["Overview", "Transactions", "Imports", "Accounts"]
)

with overview_tab:
    income = filtered.loc[filtered["transaction_type"] == "income", "amount"].sum()
    expenses = filtered.loc[filtered["transaction_type"] == "expense", "amount"].sum()
    net = income - expenses
    col1, col2, col3, col4 = st.columns(4)
    col1.metric("Income", f"{selected_currency} {income:,.2f}")
    col2.metric("Expenses", f"{selected_currency} {expenses:,.2f}")
    col3.metric("Net cash flow", f"{selected_currency} {net:,.2f}")
    col4.metric("Transactions", f"{len(filtered):,}")

    if filtered.empty:
        st.info(f"Drop a bank CSV or PDF into {DATA_DIR / 'accounts'} to populate the dashboard.")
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
                st.dataframe(
                    category_transactions[
                        [
                            "transaction_date",
                            "account_id",
                            "description",
                            "counterparty",
                            "amount",
                            "currency",
                        ]
                    ],
                    hide_index=True,
                )

with transactions_tab:
    st.dataframe(filtered, hide_index=True)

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

