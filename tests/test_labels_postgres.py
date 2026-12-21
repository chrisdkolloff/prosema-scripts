"""Exercise label searches against PostgreSQL, not mocked query results."""

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy.orm import Session

from app.config import settings
from app.db import engine
from app.labels import (
    LabelError,
    label_snapshot,
    latest_label_snapshot,
    search_label_articles,
    selected_label_articles,
)
from app.models import ArticleSnapshot, ArticleSnapshotRow


@pytest.fixture
def catalogue():
    connection = engine.connect()
    transaction = connection.begin()
    db = Session(bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False)
    snapshot = ArticleSnapshot(
        id=uuid.uuid4(),
        status="complete",
        created_at=datetime(2099, 1, 1, tzinfo=UTC),
        created_by_oid="labels-ci",
        created_by_name="Labels CI",
        weclapp_tenant=settings.weclapp_tenant,
        row_count=3,
        columns=[],
    )
    other = ArticleSnapshot(
        id=uuid.uuid4(),
        status="complete",
        created_at=datetime(2099, 1, 2, tzinfo=UTC),
        created_by_oid="labels-ci",
        created_by_name="Labels CI",
        weclapp_tenant="other-label-tenant",
        row_count=0,
        columns=[],
    )
    db.add_all([snapshot, other])
    db.flush()
    rows = []
    for index, (number, matchcode, group) in enumerate(
        [
            ("020.020.1850", "DSAC 833, 250", "Winkelprofile"),
            ("020.020.1851", "M%_1", "Winkelprofile"),
            ("010.030.0110", "T 309", "Schwämme"),
        ]
    ):
        item = ArticleSnapshotRow(
            id=uuid.uuid4(),
            snapshot_id=snapshot.id,
            position=index,
            article_number=number,
            article_name="Artikelname",
            active=True,
            hauptgruppe_code="historischer Gruppenname",
            untergruppe_code=group,
            data={
                "Referenz (Matchcode)": matchcode,
                "Kurzbeschreibung": "Kurztext I",
                "Hauptgruppe": "Profile",
                "Untergruppe": group,
            },
        )
        db.add(item)
        rows.append(item)
    db.flush()
    try:
        yield db, snapshot, other, rows
    finally:
        db.close()
        transaction.rollback()
        connection.close()


def test_label_search_finds_article_matchcode_group_and_literal_wildcards(catalogue):
    db, snapshot, _, rows = catalogue
    results, count = search_label_articles(db, snapshot.id, "article", "020.020.1850")
    assert count == 1 and results[0].id == rows[0].id
    results, count = search_label_articles(db, snapshot.id, "matchcode", "dsac")
    assert count == 1 and results[0].matchcode == "DSAC 833, 250"
    results, count = search_label_articles(db, snapshot.id, "matchcode", "%_")
    assert count == 1 and results[0].matchcode == "M%_1"
    for term in ("Winkelprofile", "020.020"):
        results, count = search_label_articles(db, snapshot.id, "group", term)
        assert count == 2 and {a.id for a in results} == {r.id for r in rows[:2]}


def test_label_selection_is_bound_to_search_and_original_snapshot(catalogue):
    db, snapshot, other, rows = catalogue
    result = selected_label_articles(db, snapshot.id, "group", "Winkelprofile", [rows[0].id])
    assert [a.id for a in result] == [rows[0].id]
    with pytest.raises(LabelError):
        selected_label_articles(db, snapshot.id, "group", "Winkelprofile", [rows[2].id])
    with pytest.raises(LabelError):
        selected_label_articles(db, other.id, "article", "020", [rows[0].id])


def test_label_catalogue_does_not_select_another_tenant(catalogue):
    db, snapshot, other, _ = catalogue
    assert latest_label_snapshot(db).id == snapshot.id
    assert label_snapshot(db, other.id) is None
