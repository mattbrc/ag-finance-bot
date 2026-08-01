import argparse
import calendar
import json
import os
import traceback
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import resend
import stripe
from dotenv import load_dotenv
from google.oauth2 import service_account
from googleapiclient.discovery import build


DATA_DIR = Path("data")
GOOGLE_SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
LEE_COACHING_AMOUNTS_CENTS = {19900, 29900, 34900, 39900}
ACCOUNT_KEY_ENV = {
    "studio": "STRIPE_STUDIO_API_KEY",
    "base": "STRIPE_BASE_API_KEY",
}


@dataclass
class MonthlySummary:
    month: str
    currency: str
    successful_charge_count: int
    gross_revenue: float
    stripe_fees: float
    net_revenue: float


@dataclass
class ChargeRecord:
    id: str
    created: int
    status: str
    paid: bool
    captured: bool
    amount_cents: int
    currency: str
    fee_cents: int
    net_cents: int


@dataclass
class ChargeDebugRow:
    id: str
    created_utc: str
    created_local: str
    status: str
    paid: bool
    captured: bool
    amount: float
    currency: str
    stripe_fee: float
    net: float
    classification: Optional[str]


@dataclass
class BaseAccountBreakdown:
    month: str
    currency: str
    successful_charge_count: int
    substack_revenue: float
    lee_coaching_revenue: float
    stripe_fees: float
    net_revenue: float


@dataclass
class SyncResult:
    month: str
    month_header: str
    month_header_row: int
    sheet_tab: str
    summary_paths: dict[str, str]
    source_summaries: dict[str, dict]
    updated_cells: list[dict[str, object]]
    total_updated_cells: int


def load_env() -> None:
    load_dotenv()


def resolve_api_key(account: str) -> str:
    env_var = ACCOUNT_KEY_ENV.get(account)
    if env_var is None:
        supported = ", ".join(sorted(ACCOUNT_KEY_ENV))
        raise SystemExit(
            f"Unsupported account '{account}'. Supported accounts: {supported}"
        )

    api_key = os.getenv(env_var)
    if not api_key:
        raise SystemExit(f"Missing {env_var} in environment or .env")
    return api_key


def load_config(account: str) -> None:
    stripe.api_key = resolve_api_key(account)


def require_env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise SystemExit(f"Missing {name} in environment or .env")
    return value


def get_env(name: str) -> Optional[str]:
    value = os.getenv(name)
    if not value:
        return None
    return value


def build_sheets_service():
    service_account_file = require_env("GOOGLE_SERVICE_ACCOUNT_FILE")
    if not Path(service_account_file).exists():
        raise SystemExit(
            f"GOOGLE_SERVICE_ACCOUNT_FILE does not exist: {service_account_file}"
        )

    credentials = service_account.Credentials.from_service_account_file(
        service_account_file,
        scopes=GOOGLE_SCOPES,
    )
    return build("sheets", "v4", credentials=credentials)


def build_sheet_url() -> str:
    sheet_id = require_env("GOOGLE_SHEET_ID")
    return f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit"


def send_sync_email(subject: str, html: str) -> None:
    api_key = require_env("RESEND_API_KEY")
    from_email = require_env("RESEND_FROM_EMAIL")
    resend.api_key = api_key
    resend.Emails.send(
        {
            "from": from_email,
            "to": ["director@acidgambit.com"],
            "cc": ["lee@acidgambit.com"],
            "subject": subject,
            "html": html,
        }
    )


def maybe_send_sync_success_email(result: SyncResult) -> None:
    if not get_env("RESEND_API_KEY") or not get_env("RESEND_FROM_EMAIL"):
        return

    updated_rows = "".join(
        f"<li><strong>{item['label']}</strong>: {item['value']} ({item['range']})</li>"
        for item in result.updated_cells
    )
    subject = f"AG Auto Finance Success: {result.month}"
    html = (
        f"<p>Monthly finance sync succeeded for <strong>{result.month}</strong>.</p>"
        f"<p><a href=\"{build_sheet_url()}\">Open Google Sheet</a></p>"
        f"<p>Updated cells:</p><ul>{updated_rows}</ul>"
        f"<p>Total updated cells: {result.total_updated_cells}</p>"
        f"<p>Studio summary path: {result.summary_paths['studio']}</p>"
        f"<p>Base summary path: {result.summary_paths['base']}</p>"
    )
    send_sync_email(subject, html)


def maybe_send_sync_failure_email(month: Optional[str], error: Exception) -> None:
    if not get_env("RESEND_API_KEY") or not get_env("RESEND_FROM_EMAIL"):
        return

    resolved_month = month or "prior UTC month"
    subject = f"AG Auto Finance Failure: {resolved_month}"
    error_html = "<br>".join(traceback.format_exception_only(type(error), error)).strip()
    html = (
        f"<p>Monthly finance sync failed for <strong>{resolved_month}</strong>.</p>"
        f"<p><a href=\"{build_sheet_url()}\">Open Google Sheet</a></p>"
        f"<p>Error:</p><pre>{error_html}</pre>"
    )
    send_sync_email(subject, html)


def get_sheet_values(sheet_range: str) -> list[list[str]]:
    sheet_id = require_env("GOOGLE_SHEET_ID")
    service = build_sheets_service()
    response = (
        service.spreadsheets()
        .values()
        .get(spreadsheetId=sheet_id, range=sheet_range)
        .execute()
    )
    return response.get("values", [])


def normalize_sheet_label(value: str) -> str:
    return " ".join(value.strip().lower().split())


def column_index_to_a1(column_index: int) -> str:
    result = ""
    index = column_index + 1
    while index > 0:
        index, remainder = divmod(index - 1, 26)
        result = chr(65 + remainder) + result
    return result


def find_month_column(values: list[list[str]], month_name: str) -> tuple[int, int]:
    target = normalize_sheet_label(month_name)
    for row_index, row in enumerate(values):
        for column_index, cell in enumerate(row):
            if normalize_sheet_label(cell) == target:
                return row_index, column_index
    raise SystemExit(f"Could not find month header '{month_name}' in sheet")


def find_label_row(values: list[list[str]], label: str) -> int:
    target = normalize_sheet_label(label)
    for row_index, row in enumerate(values):
        if not row:
            continue
        if normalize_sheet_label(row[0]) == target:
            return row_index
    raise SystemExit(f"Could not find row label '{label}' in sheet")


def parse_month(month: Optional[str]) -> tuple[int, int]:
    if month is None:
        now = datetime.now(timezone.utc)
        year = now.year
        month_num = now.month - 1
        if month_num == 0:
            year -= 1
            month_num = 12
        return year, month_num

    try:
        parsed = datetime.strptime(month, "%Y-%m")
    except ValueError as exc:
        raise SystemExit("Month must be in YYYY-MM format") from exc
    return parsed.year, parsed.month


def month_range(year: int, month: int) -> tuple[int, int]:
    start = datetime(year, month, 1, tzinfo=timezone.utc)
    if month == 12:
        end = datetime(year + 1, 1, 1, tzinfo=timezone.utc)
    else:
        end = datetime(year, month + 1, 1, tzinfo=timezone.utc)
    return int(start.timestamp()), int(end.timestamp())


def classify_base_charge(amount_cents: int) -> str:
    if amount_cents in LEE_COACHING_AMOUNTS_CENTS:
        return "lee coaching"
    return "substack"


def fetch_successful_charges(year: int, month: int) -> list[ChargeRecord]:
    start_ts, end_ts = month_range(year, month)
    rows = []

    charges = stripe.Charge.list(
        created={"gte": start_ts, "lt": end_ts},
        limit=100,
        expand=["data.balance_transaction"],
    )

    for charge in charges.auto_paging_iter():
        if charge.status != "succeeded":
            continue

        balance_transaction = charge.balance_transaction
        rows.append(
            ChargeRecord(
                id=charge.id,
                created=charge.created,
                status=charge.status,
                paid=bool(charge.paid),
                captured=bool(charge.captured),
                amount_cents=charge.amount,
                currency=charge.currency,
                fee_cents=(balance_transaction.fee or 0) if balance_transaction else 0,
                net_cents=(balance_transaction.net or 0) if balance_transaction else 0,
            )
        )

    return rows


def fetch_monthly_summary(year: int, month: int) -> MonthlySummary:
    charges = fetch_successful_charges(year, month)

    gross_cents = sum(charge.amount_cents for charge in charges)
    fee_cents = sum(charge.fee_cents for charge in charges)
    net_cents = sum(charge.net_cents for charge in charges)
    currency = charges[0].currency if charges else "usd"

    return MonthlySummary(
        month=f"{year:04d}-{month:02d}",
        currency=currency.upper(),
        successful_charge_count=len(charges),
        gross_revenue=round(gross_cents / 100, 2),
        stripe_fees=round(fee_cents / 100, 2),
        net_revenue=round(net_cents / 100, 2),
    )


def debug_monthly_charges(account: str, year: int, month: int) -> list[ChargeDebugRow]:
    rows = []
    for charge in fetch_successful_charges(year, month):
        created_dt = datetime.fromtimestamp(charge.created).astimezone()
        rows.append(
            ChargeDebugRow(
                id=charge.id,
                created_utc=datetime.fromtimestamp(
                    charge.created, tz=timezone.utc
                ).strftime("%Y-%m-%d %H:%M:%S UTC"),
                created_local=created_dt.strftime("%Y-%m-%d %H:%M:%S %Z"),
                status=charge.status,
                paid=charge.paid,
                captured=charge.captured,
                amount=round(charge.amount_cents / 100, 2),
                currency=charge.currency.upper(),
                stripe_fee=round(charge.fee_cents / 100, 2),
                net=round(charge.net_cents / 100, 2),
                classification=(
                    classify_base_charge(charge.amount_cents)
                    if account == "base"
                    else None
                ),
            )
        )

    return rows


def fetch_base_account_breakdown(year: int, month: int) -> BaseAccountBreakdown:
    charges = fetch_successful_charges(year, month)
    substack_cents = 0
    lee_coaching_cents = 0

    for charge in charges:
        if classify_base_charge(charge.amount_cents) == "lee coaching":
            lee_coaching_cents += charge.amount_cents
        else:
            substack_cents += charge.amount_cents

    fee_cents = sum(charge.fee_cents for charge in charges)
    net_cents = sum(charge.net_cents for charge in charges)
    currency = charges[0].currency if charges else "usd"

    return BaseAccountBreakdown(
        month=f"{year:04d}-{month:02d}",
        currency=currency.upper(),
        successful_charge_count=len(charges),
        substack_revenue=round(substack_cents / 100, 2),
        lee_coaching_revenue=round(lee_coaching_cents / 100, 2),
        stripe_fees=round(fee_cents / 100, 2),
        net_revenue=round(net_cents / 100, 2),
    )


def write_summary(summary, account: str) -> Path:
    DATA_DIR.mkdir(exist_ok=True)
    output_path = DATA_DIR / f"{summary.month}-{account}-summary.json"
    output_path.write_text(json.dumps(asdict(summary), indent=2) + "\n")
    return output_path


def test_connection() -> None:
    account = stripe.Account.retrieve()
    print(
        json.dumps(
            {
                "id": account.id,
                "business_type": account.business_type,
                "country": account.country,
                "default_currency": account.default_currency,
            },
            indent=2,
        )
    )


def test_sheets_connection() -> None:
    sheet_id = require_env("GOOGLE_SHEET_ID")
    sheet_tab = require_env("GOOGLE_SHEET_TAB")

    service = build_sheets_service()
    metadata = service.spreadsheets().get(spreadsheetId=sheet_id).execute()
    sample_range = f"{sheet_tab}!A1:N8"
    values_response = (
        service.spreadsheets()
        .values()
        .get(spreadsheetId=sheet_id, range=sample_range)
        .execute()
    )

    print(
        json.dumps(
            {
                "spreadsheet_title": metadata.get("properties", {}).get("title"),
                "sheet_tab": sheet_tab,
                "sample_range": sample_range,
                "rows_read": len(values_response.get("values", [])),
                "values": values_response.get("values", []),
            },
            indent=2,
        )
    )


def write_sheet_cell(cell: str, value: str) -> None:
    sheet_id = require_env("GOOGLE_SHEET_ID")
    sheet_tab = require_env("GOOGLE_SHEET_TAB")
    target_range = f"{sheet_tab}!{cell}"

    service = build_sheets_service()
    update_response = (
        service.spreadsheets()
        .values()
        .update(
            spreadsheetId=sheet_id,
            range=target_range,
            valueInputOption="USER_ENTERED",
            body={"values": [[value]]},
        )
        .execute()
    )
    read_back = (
        service.spreadsheets()
        .values()
        .get(spreadsheetId=sheet_id, range=target_range)
        .execute()
    )

    print(
        json.dumps(
            {
                "updated_range": update_response.get("updatedRange"),
                "updated_cells": update_response.get("updatedCells"),
                "read_back": read_back.get("values", []),
            },
            indent=2,
        )
    )


def sync_studio_sheet(month: Optional[str]) -> SyncResult:
    year, month_num = parse_month(month)
    month_name = calendar.month_name[month_num]
    load_config("studio")
    studio_summary = fetch_monthly_summary(year, month_num)
    studio_output_path = write_summary(studio_summary, "studio")

    load_config("base")
    base_summary = fetch_base_account_breakdown(year, month_num)
    base_output_path = write_summary(base_summary, "base")

    sheet_id = require_env("GOOGLE_SHEET_ID")
    sheet_tab = require_env("GOOGLE_SHEET_TAB")
    values = get_sheet_values(f"{sheet_tab}!A1:N40")
    month_row_index, month_column_index = find_month_column(values, month_name)

    label_to_value = {
        "app": studio_summary.gross_revenue,
        "substack": base_summary.substack_revenue,
        "lee coaching": base_summary.lee_coaching_revenue,
        "process. fees": round(
            studio_summary.stripe_fees + base_summary.stripe_fees,
            2,
        ),
    }

    updates = []
    for label, value in label_to_value.items():
        row_index = find_label_row(values, label)
        cell_a1 = f"{column_index_to_a1(month_column_index)}{row_index + 1}"
        updates.append(
            {
                "range": f"{sheet_tab}!{cell_a1}",
                "values": [[value]],
                "label": label,
            }
        )

    service = build_sheets_service()
    batch_response = (
        service.spreadsheets()
        .values()
        .batchUpdate(
            spreadsheetId=sheet_id,
            body={
                "valueInputOption": "USER_ENTERED",
                "data": [
                    {"range": item["range"], "values": item["values"]}
                    for item in updates
                ],
            },
        )
        .execute()
    )

    return SyncResult(
        month=studio_summary.month,
        month_header=month_name,
        month_header_row=month_row_index + 1,
        sheet_tab=sheet_tab,
        summary_paths={
            "studio": str(studio_output_path),
            "base": str(base_output_path),
        },
        source_summaries={
            "studio": asdict(studio_summary),
            "base": asdict(base_summary),
        },
        updated_cells=[
            {
                "label": item["label"],
                "range": item["range"],
                "value": item["values"][0][0],
            }
            for item in updates
        ],
        total_updated_cells=batch_response.get("totalUpdatedCells", 0),
    )


def print_charge_debug(account: str, month: Optional[str]) -> None:
    year, month_num = parse_month(month)
    rows = debug_monthly_charges(account, year, month_num)
    print(
        json.dumps(
            {
                "account": account,
                "month": f"{year:04d}-{month_num:02d}",
                "charge_count": len(rows),
                "charges": [asdict(row) for row in rows],
            },
            indent=2,
        )
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Monthly Stripe finance automation starter"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    test_parser = subparsers.add_parser(
        "test-connection", help="Validate Stripe credentials"
    )
    test_parser.add_argument(
        "--account",
        required=True,
        choices=sorted(ACCOUNT_KEY_ENV),
        help="Stripe account alias to use",
    )

    summary_parser = subparsers.add_parser(
        "summary", help="Write a monthly summary JSON file"
    )
    summary_parser.add_argument(
        "--account",
        required=True,
        choices=sorted(ACCOUNT_KEY_ENV),
        help="Stripe account alias to use",
    )
    summary_parser.add_argument(
        "--month",
        help="Month in YYYY-MM format. Defaults to the prior UTC month.",
    )

    subparsers.add_parser(
        "test-sheets",
        help="Validate Google Sheets credentials and read a sample range",
    )

    write_cell_parser = subparsers.add_parser(
        "write-cell",
        help="Write a single explicit cell in the configured Google Sheet tab",
    )
    write_cell_parser.add_argument(
        "--cell",
        required=True,
        help="A1 cell reference within the configured sheet tab, for example D5",
    )
    write_cell_parser.add_argument(
        "--value",
        required=True,
        help="Value to write using USER_ENTERED semantics",
    )

    sync_studio_parser = subparsers.add_parser(
        "sync-studio-sheet",
        help="Fetch both Stripe accounts and write the month's revenue and fees into the configured sheet",
    )
    sync_studio_parser.add_argument(
        "--month",
        help="Month in YYYY-MM format. Defaults to the prior UTC month.",
    )

    debug_charges_parser = subparsers.add_parser(
        "debug-charges",
        help="Print the successful Stripe charges included for a given month",
    )
    debug_charges_parser.add_argument(
        "--account",
        required=True,
        choices=sorted(ACCOUNT_KEY_ENV),
        help="Stripe account alias to use",
    )
    debug_charges_parser.add_argument(
        "--month",
        help="Month in YYYY-MM format. Defaults to the prior UTC month.",
    )

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    load_env()

    if args.command == "test-connection":
        load_config(args.account)
        test_connection()
        return

    if args.command == "summary":
        load_config(args.account)
        year, month = parse_month(args.month)
        summary = fetch_monthly_summary(year, month)
        output_path = write_summary(summary, args.account)
        print(json.dumps(asdict(summary), indent=2))
        print(f"Wrote {output_path}")
        return

    if args.command == "test-sheets":
        test_sheets_connection()
        return

    if args.command == "write-cell":
        write_sheet_cell(args.cell, args.value)
        return

    if args.command == "sync-studio-sheet":
        try:
            result = sync_studio_sheet(args.month)
            print(json.dumps(asdict(result), indent=2))
            try:
                maybe_send_sync_success_email(result)
            except Exception as email_error:
                print(f"Warning: failed to send success email: {email_error}")
            return
        except Exception as sync_error:
            try:
                maybe_send_sync_failure_email(args.month, sync_error)
            except Exception as email_error:
                print(f"Warning: failed to send failure email: {email_error}")
            raise

    if args.command == "debug-charges":
        load_config(args.account)
        print_charge_debug(args.account, args.month)
        return

    raise SystemExit(f"Unsupported command: {args.command}")


if __name__ == "__main__":
    main()
