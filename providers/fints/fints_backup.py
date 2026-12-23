"""Bundled fints-backup store and interactive account reader."""
import argparse
import datetime as dt
import getpass
import hashlib
import json
import os
import re
import tempfile
import time
from decimal import Decimal
from pathlib import Path
from collections.abc import Iterable as IterableABC
from typing import Any, Iterable, Optional

from fints.camt_parser import camt053_to_dict
from fints.client import FinTS3PinTanClient, NeedTANResponse
from fints.models import Transaction
from fints.utils import minimal_interactive_cli_bootstrap


DEFAULT_INITIAL_START_DATE = dt.date(2000, 1, 1)
DEFAULT_LOOKBACK_DAYS = 3
DEFAULT_DECOUPLED_POLL_INTERVAL_SECONDS = 5
DEFAULT_DECOUPLED_TIMEOUT_SECONDS = 180


def required_env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise SystemExit(f"Missing {name}.")
    return value


def parse_date(value: str) -> dt.date:
    return dt.date.fromisoformat(value)


def atomic_write(path: Path, data: bytes, mode: Optional[int] = None) -> None:
    """Replace a file in one step, so an interrupted run never leaves half a file behind."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        if mode is not None:
            os.chmod(temporary, mode)
        elif path.exists():
            os.chmod(temporary, path.stat().st_mode & 0o777)
        else:
            os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise


def iban_key(value: str) -> str:
    return re.sub(r"\s+", "", value).upper()


def selected_ibans() -> Optional[set[str]]:
    """The IBANs FINTS_ACCOUNTS names (separated by commas), or None for every account."""
    value = os.getenv("FINTS_ACCOUNTS", "")
    ibans = {iban_key(part) for part in re.split(r"[,;\n]", value) if part.strip()}
    return ibans or None


def env_flag(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes", "on"}


def json_value(value: Any) -> Any:
    if isinstance(value, dt.datetime):
        return value.isoformat()
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, bytes):
        return value.hex()
    if isinstance(value, list):
        return [json_value(item) for item in value]
    if isinstance(value, tuple):
        return [json_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): json_value(item) for key, item in value.items()}
    return value


def transaction_data(transaction: Any) -> dict[str, Any]:
    return dict(getattr(transaction, "data", {}) or {})


def transaction_date(transaction: Any) -> Optional[dt.date]:
    data = transaction_data(transaction)
    value = data.get("date") or data.get("entry_date") or getattr(transaction, "date", None)
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    if isinstance(value, str) and value:
        return dt.date.fromisoformat(value[:10])
    return None


def entry_date(row: dict[str, Any]) -> Optional[dt.date]:
    """The day the bank booked a stored row.

    A row's `booking_date` is the value date the library reports first, which can lie weeks after
    the booking (quarterly charges) or before it; the booking day is in the raw data.
    """
    raw = row.get("raw") or {}
    value = raw.get("entry_date") or raw.get("BookingDate.Date") or raw.get("guessed_entry_date") or row.get("booking_date")
    return dt.date.fromisoformat(str(value)[:10]) if value else None


def transaction_amount(transaction: Any) -> str:
    data = transaction_data(transaction)
    raw = data.get("amount")
    if isinstance(raw, (list, tuple)) and raw:
        raw = raw[0]
    if raw is None or raw == "":
        amount = getattr(transaction, "amount", None)
        raw = amount.amount if hasattr(amount, "amount") else amount
    return "" if raw is None else str(raw)


def is_transaction_like(item: Any) -> bool:
    data = getattr(item, "data", None)
    if not isinstance(data, dict):
        return False
    return bool(data) or any(hasattr(item, attr) for attr in ("amount", "date"))


def flatten_transactions(items: Iterable[Any]) -> list[Any]:
    flattened: list[Any] = []
    for item in items:
        if isinstance(item, bytes) and item.lstrip().startswith(b"<?xml"):
            flattened.extend(Transaction(data) for data in camt053_to_dict(item))
        elif item is None:
            continue
        elif is_transaction_like(item):
            flattened.append(item)
        elif isinstance(item, IterableABC) and not isinstance(item, (str, bytes, dict)):
            flattened.extend(flatten_transactions(item))
        else:
            flattened.append(item)
    return flattened


def normalize_transaction(transaction: Any) -> dict[str, Any]:
    data = json_value(transaction_data(transaction))
    booking_date = transaction_date(transaction)
    purpose = data.get("purpose") or data.get("transaction_details") or ""
    applicant_name = data.get("applicant_name") or data.get("name") or ""
    posting_text = data.get("posting_text") or ""

    row = {
        "booking_date": booking_date.isoformat() if booking_date else None,
        "amount": transaction_amount(transaction),
        "applicant_name": applicant_name,
        "purpose": purpose,
        "posting_text": posting_text,
        "raw": data,
    }
    identity_payload = json.dumps(row, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    row["id"] = hashlib.sha256(identity_payload.encode("utf-8")).hexdigest()
    return row


def comparable_amount(value: Any) -> str:
    if isinstance(value, (list, tuple)) and value:
        return str(value[0])
    return str(value or "")


def row_dedupe_key(row: dict[str, Any]) -> str:
    raw = row.get("raw") or {}
    bank_reference = raw.get("bank_reference") or raw.get("AccountServicerReference")
    if bank_reference:
        return json.dumps(
            [
                bank_reference,
                row.get("booking_date") or raw.get("date") or raw.get("ValueDate.Date"),
                comparable_amount(raw.get("amount") or raw.get("Amount") or row.get("amount")),
                row.get("purpose") or raw.get("purpose"),
            ],
            sort_keys=True,
            ensure_ascii=False,
        )
    return row.get("id") or json.dumps(row, sort_keys=True, ensure_ascii=False)


def prefer_row(existing: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    existing_amount = str(existing.get("amount") or "")
    candidate_amount = str(candidate.get("amount") or "")
    if existing_amount.startswith("Amount(") and not candidate_amount.startswith("Amount("):
        return candidate
    if not existing.get("raw") and candidate.get("raw"):
        return candidate
    return existing


def account_to_record(account: Any) -> dict[str, Any]:
    return {
        "iban": getattr(account, "iban", None),
        "bic": getattr(account, "bic", None),
        "account_number": getattr(account, "accountnumber", None) or getattr(account, "account_number", None),
        "subaccount": getattr(account, "subaccount", None),
        "blz": getattr(account, "blz", None),
        "owner_name": getattr(account, "owner_name", None),
        "currency": getattr(account, "currency", None),
    }


def account_key(account: dict[str, Any]) -> str:
    raw = account.get("iban") or "-".join(
        str(part) for part in (account.get("blz"), account.get("account_number"), account.get("subaccount")) if part
    )
    if not raw:
        raw = "unknown-account"
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", raw)


class BackupStore:
    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)

    def account_file(self, iban_or_key: str) -> Path:
        return self.root / f"{account_key({'iban': iban_or_key})}.jsonl"

    def metadata_file(self) -> Path:
        return self.root / "accounts.json"

    def status_file(self) -> Path:
        return self.root / "last-run.json"

    def save_accounts(self, accounts: list[dict[str, Any]]) -> None:
        atomic_write(
            self.metadata_file(),
            (json.dumps(json_value(accounts), indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8"),
        )

    def load_accounts(self) -> list[dict[str, Any]]:
        if not self.metadata_file().exists():
            return []
        return json.loads(self.metadata_file().read_text(encoding="utf-8"))

    def write_status(self, status: dict[str, Any]) -> None:
        atomic_write(
            self.status_file(),
            (json.dumps(json_value(status), indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8"),
        )

    def load_transactions(self, iban_or_key: str) -> list[dict[str, Any]]:
        path = self.account_file(iban_or_key)
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def is_valid_row(self, row: dict[str, Any]) -> bool:
        return bool(row.get("booking_date") or row.get("amount") or row.get("purpose") or row.get("raw"))

    def latest_booking_date(self, iban_or_key: str, max_date: Optional[dt.date] = None) -> Optional[dt.date]:
        dates = [row.get("booking_date") for row in self.load_transactions(iban_or_key)]
        parsed = [dt.date.fromisoformat(value) for value in dates if value]
        if max_date is not None:
            parsed = [value for value in parsed if value <= max_date]
        return max(parsed) if parsed else None

    def latest_entry_date(self, iban_or_key: str, max_date: Optional[dt.date] = None) -> Optional[dt.date]:
        """The latest day the bank booked a stored row on, the start for the next sync."""
        parsed = [day for day in map(entry_date, self.load_transactions(iban_or_key)) if day]
        if max_date is not None:
            parsed = [value for value in parsed if value <= max_date]
        return max(parsed) if parsed else None

    def dedupe_rows(self, rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
        by_key: dict[str, dict[str, Any]] = {}
        for row in rows:
            if not self.is_valid_row(row):
                continue
            key = row_dedupe_key(row)
            by_key[key] = prefer_row(by_key[key], row) if key in by_key else row
        return list(by_key.values())

    def merge_transactions(self, account: dict[str, Any], transactions: Iterable[Any]) -> int:
        key = account_key(account)
        rows = self.dedupe_rows(self.load_transactions(key))
        seen_ids = {row["id"] for row in rows}
        seen_keys = {row_dedupe_key(row) for row in rows}
        written = 0
        for transaction in flatten_transactions(transactions):
            row = normalize_transaction(transaction)
            if not self.is_valid_row(row):
                continue
            dedupe_key = row_dedupe_key(row)
            if row["id"] not in seen_ids and dedupe_key not in seen_keys:
                rows.append(row)
                seen_ids.add(row["id"])
                seen_keys.add(dedupe_key)
                written += 1

        rows.sort(key=lambda row: (row.get("booking_date") or "", row.get("id") or ""))
        atomic_write(
            self.account_file(key),
            "".join(json.dumps(row, sort_keys=True, ensure_ascii=False) + "\n" for row in rows).encode("utf-8"),
        )
        return written


def read_state(path: Path) -> Optional[bytes]:
    return path.read_bytes() if path.exists() else None


def write_state(path: Path, data: bytes) -> None:
    atomic_write(path, data, mode=0o600)


def ask_for_tan(client: FinTS3PinTanClient, response: NeedTANResponse, allow_tan: bool = True):
    if not allow_tan:
        raise SystemExit("Owner approval required.")
    print(response.challenge)
    if response.decoupled:
        interval = int(os.getenv("FINTS_DECOUPLED_POLL_INTERVAL_SECONDS", str(DEFAULT_DECOUPLED_POLL_INTERVAL_SECONDS)))
        timeout = int(os.getenv("FINTS_DECOUPLED_TIMEOUT_SECONDS", str(DEFAULT_DECOUPLED_TIMEOUT_SECONDS)))
        deadline = time.monotonic() + timeout
        attempt = 1
        while True:
            result = client.send_tan(response, "")
            if not isinstance(result, NeedTANResponse):
                return result
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Approval still pending after {timeout}s.")
            print(f"Waiting for approval, checking in {interval}s (attempt {attempt})")
            attempt += 1
            response = result
            time.sleep(interval)
    else:
        tan = getpass.getpass("TAN: ")
        return client.send_tan(response, tan)


def build_client() -> FinTS3PinTanClient:
    state_file = Path(os.getenv("FINTS_STATE_FILE", ".fints-client-state"))
    pin = os.getenv("FINTS_PIN") or getpass.getpass("Banking-PIN: ")
    return FinTS3PinTanClient(
        required_env("FINTS_BLZ"),
        required_env("FINTS_USER_ID"),
        pin,
        required_env("FINTS_SERVER"),
        customer_id=os.getenv("FINTS_CUSTOMER_ID") or None,
        product_id=required_env("FINTS_PRODUCT_ID"),
        from_data=read_state(state_file),
    )


def fetch_transactions(
    client: FinTS3PinTanClient,
    account: Any,
    start_date: dt.date,
    end_date: dt.date,
    allow_tan: bool = True,
):
    result = client.get_transactions(account, start_date=start_date, end_date=end_date)
    if isinstance(result, NeedTANResponse):
        result = ask_for_tan(client, result, allow_tan=allow_tan)
    return result


def fetch_balance(client: FinTS3PinTanClient, account: Any, allow_tan: bool = True) -> dict[str, Any]:
    result = client.get_balance(account)
    if isinstance(result, NeedTANResponse):
        result = ask_for_tan(client, result, allow_tan=allow_tan)
    amount = getattr(result, "amount", None)
    return {
        "amount": str(getattr(amount, "amount", amount)),
        "currency": getattr(amount, "currency", None),
        "date": getattr(result, "date", None),
        "fetched_at": dt.datetime.now(dt.timezone.utc),
    }


def bootstrap_client(client: FinTS3PinTanClient) -> None:
    try:
        minimal_interactive_cli_bootstrap(client)
    except KeyError:
        print("Saved TAN method unavailable. Choose a new method.")
        client.selected_security_function = None
        client.selected_tan_medium = None
        minimal_interactive_cli_bootstrap(client)
    except ValueError as exc:
        if str(exc) == "Could not find system_id":
            raise SystemExit(
                "Bank supplied no system ID. Check the registered product ID."
            ) from exc
        raise


def sync(mode: str, dry_run: bool = False, allow_tan: bool = True, rescan: bool = False) -> int:
    os.umask(0o077)

    backup_dir = Path(os.getenv("FINTS_BACKUP_DIR", "backups"))
    store = BackupStore(backup_dir)
    initial_start = parse_date(os.getenv("FINTS_INITIAL_START_DATE", DEFAULT_INITIAL_START_DATE.isoformat()))
    end_date = dt.date.today()
    started_at = dt.datetime.now(dt.timezone.utc)

    if mode == "initial" and not rescan and store.metadata_file().exists():
        account_statuses = []
        for record in store.load_accounts():
            key = account_key(record)
            existing_count = len(store.load_transactions(key))
            account_statuses.append(
                {
                    "account": key,
                    "status": "skipped_existing_initial",
                    "existing_transactions": existing_count,
                    "start_date": initial_start,
                    "end_date": end_date,
                }
            )
            print("Skipping existing account during initial import.")
        store.write_status(
            {
                "status": "ok",
                "mode": mode,
                "dry_run": dry_run,
                "allow_tan": allow_tan,
                "rescan": rescan,
                "started_at": started_at,
                "finished_at": dt.datetime.now(dt.timezone.utc),
                "new_transactions": 0,
                "accounts": account_statuses,
            }
        )
        return 0

    state_file = Path(os.getenv("FINTS_STATE_FILE", ".fints-client-state"))
    lookback_days = int(os.getenv("FINTS_SYNC_LOOKBACK_DAYS", str(DEFAULT_LOOKBACK_DAYS)))
    client = build_client()
    written_total = 0
    account_statuses: list[dict[str, Any]] = []

    try:
        bootstrap_client(client)

        with client:
            while isinstance(client.init_tan_response, NeedTANResponse):
                client.init_tan_response = ask_for_tan(client, client.init_tan_response, allow_tan=allow_tan)

            accounts = client.get_sepa_accounts()
            wanted = selected_ibans()
            if wanted is not None:
                offered = {iban_key(account.iban or "") for account in accounts}
                missing = sorted(wanted - offered)
                if missing:
                    raise SystemExit(
                        "Selected accounts unavailable for this login."
                    )
                accounts = [account for account in accounts if iban_key(account.iban or "") in wanted]
            account_records = [account_to_record(account) for account in accounts]
            balances = env_flag("FINTS_BALANCES")
            from_fetch = env_flag("FINTS_SYNC_FROM_LAST_FETCH")
            previous = {account_key(item): item for item in store.load_accounts()} if from_fetch else {}

            for account, record in zip(accounts, account_records):
                key = account_key(record)
                latest = store.latest_entry_date(key, max_date=end_date)
                existing_count = len(store.load_transactions(key))
                if mode == "initial":
                    start_date = initial_start
                elif from_fetch:
                    # An idle card can go months without bookings. Re-reading that entire
                    # period on every sync can trigger strong authentication each time.
                    through = previous.get(key, {}).get("synced_through")
                    start_date = (parse_date(through) - dt.timedelta(days=lookback_days)) if through else initial_start
                else:
                    start_date = (latest - dt.timedelta(days=lookback_days)) if latest else initial_start

                if mode == "initial" and existing_count and not rescan:
                    account_statuses.append(
                        {
                            "account": key,
                            "status": "skipped_existing_initial",
                            "existing_transactions": existing_count,
                            "start_date": start_date,
                            "end_date": end_date,
                        }
                    )
                    print("Skipping existing account during initial import.")
                    continue

                transactions = flatten_transactions(
                    fetch_transactions(client, account, start_date, end_date, allow_tan=allow_tan)
                )
                if dry_run:
                    written = len(transactions)
                else:
                    written = store.merge_transactions(record, transactions)
                if balances:
                    record["balance"] = fetch_balance(client, account, allow_tan=allow_tan)
                if from_fetch:
                    record["synced_through"] = end_date.isoformat()
                written_total += written
                account_statuses.append(
                    {
                        "account": key,
                        "status": "ok",
                        "start_date": start_date,
                        "end_date": end_date,
                        "fetched_transactions": len(transactions),
                        "new_transactions": written,
                        "existing_transactions_before": existing_count,
                    }
                )
                print(f"Read {len(transactions)} entries, added {written}.")

            if not dry_run:
                # Publish the new balances and cursors together only after a complete fetch.
                if from_fetch:
                    for record in account_records:
                        if "synced_through" not in record and account_key(record) in previous:
                            record.update(previous[account_key(record)])
                store.save_accounts(account_records)

        write_state(state_file, client.deconstruct())
        store.write_status(
            {
                "status": "ok",
                "mode": mode,
                "dry_run": dry_run,
                "allow_tan": allow_tan,
                "rescan": rescan,
                "started_at": started_at,
                "finished_at": dt.datetime.now(dt.timezone.utc),
                "new_transactions": written_total,
                "accounts": account_statuses,
            }
        )
    except ValueError as exc:
        if str(exc) == "Could not find system_id":
            store.write_status(
                {
                    "status": "error",
                    "mode": mode,
                    "started_at": started_at,
                    "finished_at": dt.datetime.now(dt.timezone.utc),
                    "error": "Could not find system_id",
                }
            )
            raise SystemExit(
                "Bank supplied no system ID. Check the registered product ID."
            ) from exc
        raise
    except BaseException as exc:
        store.write_status(
            {
                "status": "error",
                "mode": mode,
                "dry_run": dry_run,
                "allow_tan": allow_tan,
                "rescan": rescan,
                "started_at": started_at,
                "finished_at": dt.datetime.now(dt.timezone.utc),
                "error_type": type(exc).__name__,
                "error": "FinTS read failed",
                "accounts": account_statuses,
            }
        )
        raise

    return written_total


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["initial", "sync"])
    parser.add_argument("--dry-run", action="store_true", help="Read without saving new transactions")
    parser.add_argument("--no-tan", action="store_true", help="Stop if asked to confirm")
    parser.add_argument("--rescan", action="store_true", help="Include existing accounts during initial import")
    args = parser.parse_args()
    if not os.isatty(0):
        parser.error("Use an owner terminal for interactive reads and fints_sync.py for scheduled reads")
    written = sync(args.mode, dry_run=args.dry_run, allow_tan=not args.no_tan, rescan=args.rescan)
    print(f"Saved {written} new entries.")


if __name__ == "__main__":
    main()
