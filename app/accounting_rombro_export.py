"""Export weclapp accounting transactions to Rombro CSV (Treuhand)."""

from __future__ import annotations

import csv
import logging
import uuid
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from scripts.paths import DATA_DIR
from scripts.weclapp.client import WeclappClient

logger = logging.getLogger(__name__)

ZURICH = ZoneInfo("Europe/Zurich")

ROMBRO_COLUMNS = (
    "Belegnummer",
    "Datum",
    "Beschreibung",
    "Betrag",
    "Währung",
    "Wechselkurs",
    "Soll",
    "Haben",
    "MWST Code",
    "MWST Konto",
)

EXPORT_DIR = DATA_DIR / "accounting_exports"


@dataclass
class ExportStats:
    rows_written: int = 0
    transactions_seen: int = 0
    transactions_skipped: int = 0
    warnings: list[str] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return self.transactions_skipped == 0

    def summary_message(self) -> str:
        if not self.complete:
            return (
                f"Kein CSV-Download: {self.transactions_skipped} von "
                f"{self.transactions_seen} Buchungen nicht darstellbar. Bitte Hinweise prüfen."
            )
        parts = [
            f"{self.rows_written} Zeilen exportiert",
            f" ({self.transactions_seen} Buchungen vollständig berücksichtigt, inkl. Stornos",
        ]
        parts.append(").")
        if self.warnings:
            parts.append(f" {len(self.warnings)} Hinweise.")
        return "".join(parts)


def parse_export_date(raw: str, *, label: str) -> date:
    text = (raw or "").strip()
    if not text:
        raise ValueError(f"{label} fehlt.")
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"{label} ist kein gültiges Datum (JJJJ-MM-TT).") from exc


def date_to_ms(value: date, *, end_of_day: bool = False) -> int:
    if end_of_day:
        dt = datetime.combine(value, time(23, 59, 59, 999000), tzinfo=ZURICH)
    else:
        dt = datetime.combine(value, time.min, tzinfo=ZURICH)
    return int(dt.timestamp() * 1000)


def format_rombro_date(transaction_date_ms: int) -> str:
    dt = datetime.fromtimestamp(transaction_date_ms / 1000, tz=ZURICH)
    return dt.strftime("%d.%m.%Y")


def _parse_amount(raw: object) -> Decimal:
    if isinstance(raw, Decimal):
        return raw
    text = str(raw if raw is not None else "").strip()
    if not text:
        raise InvalidOperation(text)
    return Decimal(text)


def format_rombro_amount(value: Decimal) -> str:
    normalized = value.normalize()
    if normalized == normalized.to_integral_value():
        return str(int(normalized))
    text = format(normalized, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def build_ledger_lookup(client: WeclappClient) -> dict[str, str]:
    lookup: dict[str, str] = {}
    for row in client.iter_pages("ledgerAccount", params={"pageSize": 1000}):
        account_id = str(row.get("id") or "")
        number = str(row.get("accountNumber") or "").strip()
        if account_id and number:
            lookup[account_id] = number
    return lookup


def build_currency_lookup(client: WeclappClient) -> dict[str, str]:
    lookup: dict[str, str] = {}
    for row in client.iter_pages("currency", params={"pageSize": 200}):
        currency_id = str(row.get("id") or "")
        code = str(row.get("name") or row.get("currencySymbol") or "").strip()
        if currency_id and code:
            lookup[currency_id] = code
    return lookup


def fetch_accounting_transactions(
    client: WeclappClient,
    *,
    date_from: date,
    date_to: date,
    include_drafts: bool,
) -> list[dict[str, Any]]:
    if date_from > date_to:
        raise ValueError("Das Von-Datum darf nicht nach dem Bis-Datum liegen.")

    params: dict[str, Any] = {
        "pageSize": 1000,
        "sort": "transactionDate",
        "transactionDate-ge": date_to_ms(date_from),
        "transactionDate-le": date_to_ms(date_to, end_of_day=True),
    }
    rows = list(client.iter_pages("accountingTransaction", params=params))

    filtered: list[dict[str, Any]] = []
    for row in rows:
        if not include_drafts and (row.get("draft") or row.get("status") == "DRAFT"):
            continue
        filtered.append(row)
    return filtered


def _resolve_postings(
    details: list[dict[str, Any]], lookup: dict[str, str]
) -> tuple[list[tuple[str, Decimal, str]], list[tuple[str, Decimal, str]]]:
    debits: list[tuple[str, Decimal, str]] = []
    credits: list[tuple[str, Decimal, str]] = []
    for detail in details:
        side = detail.get("debitCredit")
        if side not in ("DEBIT", "CREDIT"):
            raise ValueError("Unbekannte Soll/Haben-Seite")
        try:
            amount = _parse_amount(detail.get("amount"))
        except InvalidOperation as exc:
            raise ValueError("Ungültiger Buchungsbetrag") from exc
        if not amount.is_finite() or amount < 0:
            raise ValueError("Ungültiger oder negativer Buchungsbetrag")
        if not amount:
            continue
        account_id = str(detail.get("accountId") or "")
        number = lookup.get(account_id)
        if not number:
            raise ValueError(f"Kontonummer für ledgerAccount {account_id} unbekannt")
        entries = debits if side == "DEBIT" else credits
        entries.append((number, amount, str(detail.get("description") or "").strip()))
    return debits, credits


def _balanced_pairs(debits, credits, total: Decimal):
    """Decompose the journal into CSV pairs, never pairing an account with itself.

    Preserve the gross postings if possible. The residual graph can reassign
    tentative pairs. A nonempty remainder indicates that some gross postings
    can only be paired against the same account.
    """
    source, sink = 0, 1
    debit_nodes = list(range(2, 2 + len(debits)))
    credit_nodes = list(range(2 + len(debits), 2 + len(debits) + len(credits)))
    graph: dict[int, dict[int, Decimal]] = {
        node: {} for node in [source, sink, *debit_nodes, *credit_nodes]
    }
    zero = Decimal(0)

    def edge(start, end, capacity):
        graph[start][end] = capacity
        graph[end][start] = zero

    for node, (_, amount, _) in zip(debit_nodes, debits, strict=True):
        edge(source, node, amount)
    for node, (_, amount, _) in zip(credit_nodes, credits, strict=True):
        edge(node, sink, amount)
    edges = []
    for i, (soll, debit_amount, _) in enumerate(debits):
        # Prefer exact-amount matches; use original journal order for ties.
        order = sorted(range(len(credits)), key=lambda j: credits[j][1] != debit_amount)
        for j in order:
            if soll != credits[j][0]:
                d, c = debit_nodes[i], credit_nodes[j]
                edge(d, c, min(debit_amount, credits[j][1]))
                edges.append((i, j, d, c))

    remaining = total
    while remaining:
        previous = {source: source}
        pending = deque([source])
        while pending and sink not in previous:
            start = pending.popleft()
            for end, capacity in graph[start].items():
                if capacity > 0 and end not in previous:
                    previous[end] = start
                    pending.append(end)
        if sink not in previous:
            break
        end = sink
        amount = remaining
        while end != source:
            start = previous[end]
            amount = min(amount, graph[start][end])
            end = start
        end = sink
        while end != source:
            start = previous[end]
            graph[start][end] -= amount
            graph[end][start] += amount
            end = start
        remaining -= amount

    pairs = [(i, j, graph[c][d]) for i, j, d, c in edges if graph[c][d]]
    return pairs, remaining


def _net_by_account(debits, credits) -> dict[str, Decimal]:
    amounts: dict[str, Decimal] = defaultdict(Decimal)
    for postings, sign in ((debits, 1), (credits, -1)):
        for account, amount, _ in postings:
            amounts[account] += amount * sign
    return {account: amount for account, amount in amounts.items() if amount}


def _net_same_account_postings(debits, credits):
    """Net opposing amounts per account without arbitrary cross-account offsets."""
    zero = Decimal(0)

    def totals(postings):
        balances: dict[str, Decimal] = {}
        for account, amount, _ in postings:
            balances[account] = balances.get(account, zero) + amount
        return balances

    debit_totals, credit_totals = totals(debits), totals(credits)
    offsets = {
        account: min(debit_totals[account], credit_totals[account])
        for account in debit_totals.keys() & credit_totals.keys()
    }

    def subtract(postings):
        remaining = offsets.copy()
        result = []
        for account, amount, description in postings:
            amount_cancelled = min(amount, remaining.get(account, zero))
            remaining[account] = remaining.get(account, zero) - amount_cancelled
            if amount != amount_cancelled:
                result.append((account, amount - amount_cancelled, description))
        return result

    return subtract(debits), subtract(credits), offsets


def transaction_to_rombro_rows(
    transaction: dict[str, Any],
    *,
    ledger_lookup: dict[str, str],
    currency_lookup: dict[str, str],
    warnings: list[str],
) -> list[dict[str, str]]:
    transaction_number = str(transaction.get("transactionNumber") or "").strip()
    transaction_id = str(transaction.get("id") or "").strip()
    external_number = str(transaction.get("externalRecordNumber") or "").strip()
    fallback = f"WC-TX-{transaction_number}" if transaction_number else (
        f"WC-ID-{transaction_id}" if transaction_id else ""
    )
    belegnummer = external_number or fallback
    ctx = f"Buchung {belegnummer or '(ohne Referenz)'}"
    try:
        if not belegnummer:
            raise ValueError("Keine eindeutige Belegreferenz verfügbar")
        details = transaction.get("transactionDetails") or []
        if not details:
            raise ValueError("Keine Buchungszeilen")
        debits, credits = _resolve_postings(details, ledger_lookup)
        if not debits or not credits:
            raise ValueError("Unvollständige Soll/Haben-Zeilen")
        debit_total = sum(amount for _, amount, _ in debits)
        credit_total = sum(amount for _, amount, _ in credits)
        if debit_total != credit_total:
            raise ValueError(f"Summe Soll ({debit_total}) ≠ Haben ({credit_total})")
        datum = format_rombro_date(int(transaction["transactionDate"]))
        currency_id = str(transaction.get("currencyId") or "").strip()
        currency_code = currency_lookup.get(currency_id) if currency_id else "CHF"
        if not currency_code:
            raise ValueError(f"Währung für currencyId {currency_id} unbekannt")
        original_net = _net_by_account(debits, credits)
        pairs, remaining = _balanced_pairs(debits, credits, debit_total)
        offsets = {}
        if remaining:
            debits, credits, offsets = _net_same_account_postings(debits, credits)
            pairs, remaining = _balanced_pairs(debits, credits, debit_total - sum(offsets.values()))
            if remaining:
                raise ValueError("Nettobeträge lassen sich nicht vollständig aufteilen")
        csv_debits = [(debits[i][0], amount, "") for i, _, amount in pairs]
        csv_credits = [(credits[j][0], amount, "") for _, j, amount in pairs]
        if _net_by_account(csv_debits, csv_credits) != original_net:
            raise ValueError("CSV-Kontensalden stimmen nicht mit dem Journal überein")
    except (ValueError, KeyError, TypeError, OverflowError, OSError) as exc:
        warnings.append(f"{ctx}: {exc} — übersprungen.")
        return []

    if offsets:
        amounts = ", ".join(
            f"{account}: {format_rombro_amount(amount)} {currency_code}"
            for account, amount in sorted(offsets.items())
        )
        if not pairs:
            warnings.append(f"{ctx}: Nur Gegenbewegungen auf demselben Konto ({amounts}) — keine Nettobuchung.")
            return []
        warnings.append(
            f"{ctx}: Soll-/Haben-Gegenbewegungen je Konto "
            f"im CSV saldiert ({amounts}); Kontosalden unverändert."
        )
    if not external_number:
        warnings.append(f"{ctx}: Externe Belegnummer fehlt — Ersatzreferenz verwendet.")

    base = {
        "Belegnummer": belegnummer,
        "Datum": datum,
        "Währung": currency_code,
        "Wechselkurs": _format_conversion_rate(transaction, currency_code),
        "MWST Code": "",
        "MWST Konto": "",
    }
    return [
        {
            **base,
            "Beschreibung": debits[i][2] or credits[j][2],
            "Betrag": format_rombro_amount(amount),
            "Soll": debits[i][0],
            "Haben": credits[j][0],
        }
        for i, j, amount in pairs
    ]


def _format_conversion_rate(transaction: dict[str, Any], currency_code: str) -> str:
    if currency_code.upper() == "CHF":
        return ""
    raw = transaction.get("conversionRate")
    if raw in (None, "", "1", "1.0"):
        return ""
    return str(raw).strip()


def write_rombro_csv(path: Path, rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(ROMBRO_COLUMNS), extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({col: row.get(col, "") for col in ROMBRO_COLUMNS})


def export_rombro_csv(
    client: WeclappClient,
    *,
    artifact_id: uuid.UUID,
    date_from: date,
    date_to: date,
    include_drafts: bool,
) -> tuple[Path, ExportStats]:
    stats = ExportStats()
    ledger_lookup = build_ledger_lookup(client)
    currency_lookup = build_currency_lookup(client)

    transactions = fetch_accounting_transactions(
        client,
        date_from=date_from,
        date_to=date_to,
        include_drafts=include_drafts,
    )
    stats.transactions_seen = len(transactions)

    out_rows: list[dict[str, str]] = []
    for transaction in transactions:
        rows = transaction_to_rombro_rows(
            transaction,
            ledger_lookup=ledger_lookup,
            currency_lookup=currency_lookup,
            warnings=stats.warnings,
        )
        if not rows:
            stats.transactions_skipped += 1
        out_rows.extend(rows)

    stats.rows_written = len(out_rows)
    path = EXPORT_DIR / f"{artifact_id}.csv"
    if stats.complete:
        write_rombro_csv(path, out_rows)
    else:
        path.unlink(missing_ok=True)  # An older artifact must not survive a failed retry.
    return path, stats


def run_export_job(
    client: WeclappClient,
    payload: dict[str, Any],
) -> dict[str, Any]:
    artifact_id = uuid.UUID(str(payload["artifact_id"]))
    date_from = parse_export_date(str(payload["date_from"]), label="Von-Datum")
    date_to = parse_export_date(str(payload["date_to"]), label="Bis-Datum")
    include_drafts = bool(payload.get("include_drafts", True))

    path, stats = export_rombro_csv(
        client,
        artifact_id=artifact_id,
        date_from=date_from,
        date_to=date_to,
        include_drafts=include_drafts,
    )

    if stats.rows_written == 0 and stats.transactions_seen > 0 and not stats.warnings:
        stats.warnings.append("Keine exportierbaren Zeilen — prüfen Sie Zeitraum und Filter.")

    logger.info(
        "rombro export artifact=%s rows=%s transactions=%s skipped=%s warnings=%s",
        artifact_id,
        stats.rows_written,
        stats.transactions_seen,
        stats.transactions_skipped,
        len(stats.warnings),
    )

    return {
        "message": stats.summary_message(),
        "artifact_id": str(artifact_id) if stats.complete else None,
        "filename": path.name if stats.complete else None,
        "download_ready": stats.complete,
        "row_count": stats.rows_written if stats.complete else 0,
        "transactions_seen": stats.transactions_seen,
        "transactions_skipped": stats.transactions_skipped,
        "warnings": stats.warnings[:50],
        "warning_count": len(stats.warnings),
    }
