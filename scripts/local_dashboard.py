from __future__ import annotations

import os
import sys
from datetime import date
from pathlib import Path

import duckdb
import pandas as pd
import streamlit as st

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.date_presets import DATE_PRESETS, preset_range
from scripts.local_accounts import Account, AccountError, AccountStore
from scripts.local_ingestion import (
    ACCOUNTS_DIR_NAME,
    account_folders_path,
    add_account_folder,
    load_account_folders,
)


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


st.set_page_config(page_title="Personal Finance", page_icon="💰", layout="wide")
st.title("Personal Finance")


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

if not DATABASE_PATH.exists():
    st.info(f"No database exists yet. Run setup and drop a CSV or PDF into: {DATA_DIR / 'accounts'}")
    st.stop()


@st.cache_data(ttl=5)
def load_dashboard_data(database_path: str):
    connection = duckdb.connect(database_path, read_only=True)
    try:
        filter_values = connection.execute(
            """
            SELECT
              MIN(transaction_date) AS min_date,
              MAX(transaction_date) AS max_date,
              LIST_SORT(LIST(DISTINCT account_id)) AS accounts,
              LIST_SORT(LIST(DISTINCT currency)) AS currencies
            FROM v_transactions
            """
        ).fetchone()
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
        return filter_values, transactions, imports
    finally:
        connection.close()


try:
    filter_values, all_transactions, imports = load_dashboard_data(str(DATABASE_PATH))
except duckdb.Error as exc:
    st.warning(f"The database is briefly busy processing a file. Refresh in a few seconds. ({exc})")
    st.stop()

min_date, max_date, accounts, currencies = filter_values
accounts = list(accounts or [])
currencies = list(currencies or [])

with st.sidebar:
    st.caption(f"Signed in as **{account.username}**")
    st.button("Log out", on_click=_on_log_out)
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

        categories = (
            filtered[filtered["transaction_type"] == "expense"]
            .groupby("category_id", as_index=True)["amount"]
            .sum()
            .sort_values(ascending=False)
            .head(15)
        )
        st.subheader("Spending by category")
        st.bar_chart(categories)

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

