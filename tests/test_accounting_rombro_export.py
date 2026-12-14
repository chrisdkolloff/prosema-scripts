"""Rombro accounting export from weclapp-shaped transactions."""

from __future__ import annotations

import csv
import json
import uuid
from collections import defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from app.accounting_rombro_export import (
    ROMBRO_COLUMNS,
    date_to_ms,
    export_rombro_csv,
    fetch_accounting_transactions,
    format_rombro_date,
    parse_export_date,
    run_export_job,
    transaction_to_rombro_rows,
    write_rombro_csv,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "accounting"


def _load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


LEDGER = {
    "acc-debit-1411": "1411",
    "acc-credit-904": "904",
    "acc-debit-153": "153",
    "acc-credit-3200": "3200",
}

CURRENCY = {"265": "CHF"}


def test_parse_export_date_and_range():
    assert parse_export_date("2026-01-15", label="Von") == date(2026, 1, 15)
    with pytest.raises(ValueError, match="Von-Datum"):
        parse_export_date("", label="Von-Datum")
    assert date_to_ms(date(2026, 1, 1)) < date_to_ms(date(2026, 1, 1), end_of_day=True)


def test_incoming_two_line_pairing():
    txn = _load("incoming_two_line.json")
    warnings: list[str] = []
    rows = transaction_to_rombro_rows(
        txn,
        ledger_lookup=LEDGER,
        currency_lookup=CURRENCY,
        warnings=warnings,
    )
    assert len(rows) == 1
    row = rows[0]
    assert row["Belegnummer"] == "Mietkaution Prosema // Gretzenbach"
    assert row["Soll"] == "1411"
    assert row["Haben"] == "904"
    assert row["Betrag"] == "7500"
    assert row["Währung"] == "CHF"
    assert row["Wechselkurs"] == ""
    assert row["MWST Code"] == ""
    assert format_rombro_date(txn["transactionDate"]) == row["Datum"]


def test_incoming_one_credit_multiple_debits():
    txn = _load("incoming_three_line.json")
    ledger = {
        "acc-debit-expense": "6570",
        "acc-debit-vat": "1170",
        "acc-credit-vendor": "915",
    }
    rows = transaction_to_rombro_rows(
        txn,
        ledger_lookup=ledger,
        currency_lookup=CURRENCY,
        warnings=[],
    )
    assert len(rows) == 2
    amounts = sorted(Decimal(r["Betrag"]) for r in rows)
    assert amounts == [Decimal("28.45"), Decimal("351.1")]
    assert all(r["Haben"] == "915" for r in rows)


def test_outgoing_one_debit_multiple_credits():
    txn = _load("outgoing_three_line.json")
    rows = transaction_to_rombro_rows(
        txn,
        ledger_lookup=LEDGER,
        currency_lookup=CURRENCY,
        warnings=[],
    )
    assert len(rows) == 2
    assert all(r["Belegnummer"] == "RE1009" for r in rows)
    assert all(r["Soll"] == "153" for r in rows)
    assert all(r["Haben"] == "3200" for r in rows)
    amounts = sorted(Decimal(r["Betrag"]) for r in rows)
    assert amounts == [Decimal(81), Decimal(1000)]


def _amounts_by_account(rows, side):
    totals = defaultdict(Decimal)
    for row in rows:
        totals[row[side]] += Decimal(row["Betrag"])
    return dict(totals)


def test_multi_multi_preserves_both_sides_by_account():
    txn = _load("incoming_multi_multi.json")
    warnings: list[str] = []
    ledger = {"acc-debit-a": "3200", "acc-debit-b": "2200", "acc-debit-c": "125",
              "acc-credit": "2800"}
    rows = transaction_to_rombro_rows(
        txn, ledger_lookup=ledger, currency_lookup=CURRENCY, warnings=warnings
    )
    assert not warnings
    assert _amounts_by_account(rows, "Soll") == {
        "3200": Decimal(66), "2200": Decimal("5.35"), "125": Decimal("91.35")
    }
    assert _amounts_by_account(rows, "Haben") == {"2800": Decimal("162.70")}
    assert {row["Belegnummer"] for row in rows} == {"RE1011"}


def _posting(account, side, amount):
    return {"accountId": account, "debitCredit": side, "amount": amount}


def test_repeated_accounts_on_both_sides_do_not_make_self_bookings():
    txn = _load("incoming_multi_multi.json")
    txn["transactionDetails"] = [
        _posting("A", "DEBIT", "5"), _posting("B", "DEBIT", "5"),
        _posting("C", "DEBIT", "5"), _posting("C", "CREDIT", "5"),
        _posting("B", "CREDIT", "5"), _posting("A", "CREDIT", "5"),
    ]
    ledger = {"A": "1", "B": "2", "C": "3"}
    warnings: list[str] = []
    rows = transaction_to_rombro_rows(
        txn, ledger_lookup=ledger, currency_lookup=CURRENCY, warnings=warnings
    )
    assert not warnings
    assert all(row["Soll"] != row["Haben"] for row in rows)
    assert _amounts_by_account(rows, "Soll") == _amounts_by_account(rows, "Haben")
    assert _amounts_by_account(rows, "Soll") == dict.fromkeys(ledger.values(), Decimal(5))


@pytest.mark.parametrize(("number", "reference"), [(1193, "WC-TX-1193"), (1162, "WC-TX-1162"),
                                                  (None, "WC-ID-stable-id")])
def test_missing_external_record_number_uses_stable_reference(number, reference):
    txn = _load("incoming_two_line.json")
    txn.update(externalRecordNumber=" ", transactionNumber=number, id="stable-id")
    warnings: list[str] = []
    rows = transaction_to_rombro_rows(
        txn, ledger_lookup=LEDGER, currency_lookup=CURRENCY, warnings=warnings
    )
    assert [row["Belegnummer"] for row in rows] == [reference]
    assert "Ersatzreferenz" in warnings[0]


@pytest.mark.parametrize(("details", "warning"), [
    ([_posting("A", "DEBIT", "5"), _posting("B", "CREDIT", "6")], "Summe Soll"),
    ([_posting("A", "DEBIT", "5"), _posting("X", "CREDIT", "5")], "Kontonummer"),
    ([_posting("A", "DEBIT", "5"), _posting("A", "CREDIT", "5")], "keine Nettobuchung"),
    ([_posting("A", "DEBIT", "NaN"), _posting("B", "CREDIT", "5")], "Buchungsbetrag"),
])
def test_unsafe_transactions_are_never_partially_exported(details, warning):
    txn = _load("incoming_two_line.json")
    txn["transactionDetails"] = details
    warnings: list[str] = []
    rows = transaction_to_rombro_rows(
        txn, ledger_lookup={"A": "1", "B": "2"}, currency_lookup=CURRENCY, warnings=warnings
    )
    assert rows == []
    assert warning in warnings[0]


@pytest.mark.parametrize(
    ("ref", "postings", "expected"),
    [
        ("RE1011", [
            ("3200", "CREDIT", "150.50"), ("2200", "CREDIT", "12.20"),
            ("3200", "DEBIT", "66"), ("2200", "DEBIT", "5.35"),
            ("125", "DEBIT", "91.35"),
        ], {"125": "91.35", "2200": "-6.85", "3200": "-84.50"}),
        ("RE1084", [
            ("3200", "CREDIT", "57.20"), ("2200", "CREDIT", "4.65"),
            ("3200", "DEBIT", "47.90"), ("2200", "DEBIT", "3.90"),
            ("3200", "CREDIT", "40"), ("2200", "CREDIT", "3.25"),
            ("984", "DEBIT", "53.30"),
        ], {"984": "53.30", "2200": "-4.00", "3200": "-49.30"}),
    ],
)
def test_same_account_offset_exports_the_original_account_balances(ref, postings, expected):
    txn = _load("incoming_two_line.json")
    txn["externalRecordNumber"] = ref
    txn["transactionDetails"] = [_posting(*p) for p in postings]
    warnings: list[str] = []
    rows = transaction_to_rombro_rows(
        txn, ledger_lookup={a: a for a, _, _ in postings},
        currency_lookup=CURRENCY, warnings=warnings,
    )
    assert rows and all(r["Soll"] in {"125", "984"} for r in rows)
    assert {r["Belegnummer"] for r in rows} == {ref}
    debits = _amounts_by_account(rows, "Soll")
    credits = _amounts_by_account(rows, "Haben")
    assert {a: debits.get(a, 0) - credits.get(a, 0) for a in debits.keys() | credits.keys()} == {
        a: Decimal(v) for a, v in expected.items()
    }
    assert len(warnings) == 1 and "saldiert" in warnings[0]


class _FakeClient:
    def __init__(self, transactions: list[dict]):
        self._transactions = transactions

    def iter_pages(self, entity: str, *, params=None, page_size=None):
        if entity == "accountingTransaction":
            rows = self._transactions
            if params:
                lo = params.get("transactionDate-ge")
                hi = params.get("transactionDate-le")
                if lo is not None:
                    rows = [r for r in rows if r["transactionDate"] >= lo]
                if hi is not None:
                    rows = [r for r in rows if r["transactionDate"] <= hi]
            yield from rows
            return
        if entity == "ledgerAccount":
            for aid, num in LEDGER.items():
                yield {"id": aid, "accountNumber": num}
            return
        if entity == "currency":
            yield {"id": "265", "name": "CHF"}
            return
        raise AssertionError(entity)


def test_fetch_includes_storno_and_only_filters_drafts_when_requested():
    txns = [
        {
            "transactionDate": 1789509600000,
            "reverseTransaction": True,
            "draft": False,
            "status": "ESTABLISHED",
        },
        {
            "transactionDate": 1789509600000,
            "reverseTransaction": False,
            "draft": True,
            "status": "DRAFT",
        },
    ]
    client = _FakeClient(txns)
    all_rows = fetch_accounting_transactions(
        client,
        date_from=date(2026, 1, 1),
        date_to=date(2026, 12, 31),
        include_drafts=True,
    )
    assert len(all_rows) == 2

    no_drafts = fetch_accounting_transactions(
        client,
        date_from=date(2026, 1, 1),
        date_to=date(2026, 12, 31),
        include_drafts=False,
    )
    assert len(no_drafts) == 1
    assert no_drafts[0]["status"] == "ESTABLISHED"


def test_write_rombro_csv_header(tmp_path: Path):
    path = tmp_path / "out.csv"
    write_rombro_csv(
        path,
        [
            {
                "Belegnummer": "RE1009",
                "Datum": "15.09.2026",
                "Beschreibung": "Test",
                "Betrag": "100",
                "Währung": "CHF",
                "Wechselkurs": "",
                "Soll": "153",
                "Haben": "3200",
                "MWST Code": "",
                "MWST Konto": "",
            }
        ],
    )
    text = path.read_text(encoding="utf-8")
    assert text.startswith(",".join(ROMBRO_COLUMNS))
    assert "RE1009" in text


def test_export_rombro_csv_integration(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "app.accounting_rombro_export.EXPORT_DIR",
        tmp_path,
    )
    client = _FakeClient([_load("incoming_two_line.json")])
    path, stats = export_rombro_csv(
        client,
        artifact_id=uuid.uuid4(),
        date_from=date(2020, 1, 1),
        date_to=date(2030, 12, 31),
        include_drafts=True,
    )
    assert path.is_file()
    assert stats.rows_written == 1
    assert stats.transactions_seen == 1


def test_export_job_writes_balanced_split_and_fallback_in_one_csv(tmp_path, monkeypatch):
    monkeypatch.setattr("app.accounting_rombro_export.EXPORT_DIR", tmp_path)
    missing = _load("incoming_two_line.json")
    missing.update(externalRecordNumber="", transactionNumber="1162")
    split = _load("incoming_multi_multi.json")
    split["transactionDetails"] = [
        _posting("acc-debit-1411", "DEBIT", "30"),
        _posting("acc-debit-153", "DEBIT", "20"),
        _posting("acc-credit-904", "CREDIT", "20"),
        _posting("acc-credit-3200", "CREDIT", "30"),
    ]
    result = run_export_job(_FakeClient([missing, split]), {
        "artifact_id": "00000000-0000-0000-0000-000000000001", "date_from": "2025-01-01",
        "date_to": "2027-01-01", "include_drafts": True, "include_storno": False,
    })
    assert result["transactions_skipped"] == 0
    assert result["row_count"] == 3
    assert result["warning_count"] == 1
    with (tmp_path / result["filename"]).open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        assert reader.fieldnames == list(ROMBRO_COLUMNS)
        assert {row["Belegnummer"] for row in reader} == {"RE1011", "WC-TX-1162"}


def test_export_includes_storno_even_if_a_legacy_job_opted_out(tmp_path, monkeypatch):
    monkeypatch.setattr("app.accounting_rombro_export.EXPORT_DIR", tmp_path)
    original = _load("incoming_two_line.json")
    original.update(externalRecordNumber="RE1043", transactionNumber="1165")
    original["transactionDetails"] = [
        _posting("acc-debit-153", "DEBIT", "1478"),
        _posting("acc-credit-3200", "CREDIT", "1478"),
    ]
    reversal = original.copy()
    reversal.update(
        externalRecordNumber="CLX1000", transactionNumber="1166", reverseTransaction=True,
        transactionDetails=[
            {**posting, "debitCredit": "CREDIT" if posting["debitCredit"] == "DEBIT" else "DEBIT"}
            for posting in original["transactionDetails"]
        ],
    )
    result = run_export_job(_FakeClient([original, reversal]), {
        "artifact_id": str(uuid.uuid4()), "date_from": "2025-01-01",
        "date_to": "2027-01-01", "include_storno": False,
    })
    assert result["download_ready"] is True
    assert result["transactions_seen"] == 2
    with (tmp_path / result["filename"]).open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert [(r["Belegnummer"], r["Soll"], r["Haben"], r["Betrag"]) for r in rows] == [
        ("RE1043", "153", "3200", "1478"),
        ("CLX1000", "3200", "153", "1478"),
    ]


def test_unbalanced_transaction_blocks_entire_download_and_removes_stale_artifact(tmp_path, monkeypatch):
    monkeypatch.setattr("app.accounting_rombro_export.EXPORT_DIR", tmp_path)
    artifact_id = uuid.uuid4()
    stale = tmp_path / f"{artifact_id}.csv"
    stale.write_text("stale", encoding="utf-8")
    valid = _load("incoming_two_line.json")
    invalid = _load("incoming_two_line.json")
    invalid["externalRecordNumber"] = "UNBALANCED"
    invalid["transactionDetails"] = [
        _posting("acc-debit-153", "DEBIT", "10"),
        _posting("acc-credit-3200", "CREDIT", "9"),
    ]
    result = run_export_job(_FakeClient([valid, invalid]), {
        "artifact_id": str(artifact_id), "date_from": "2025-01-01", "date_to": "2027-01-01",
    })
    assert result["download_ready"] is False
    assert result["row_count"] == 0
    assert result["transactions_seen"] == 2
    assert result["transactions_skipped"] == 1
    assert result["artifact_id"] is None
    assert "UNBALANCED" in result["warnings"][0]
    assert not stale.exists()
