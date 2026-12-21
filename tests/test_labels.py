"""Warehouse labels: source fidelity, PDF geometry, selection boundaries and auth."""

from __future__ import annotations

import io
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfReader
from sqlalchemy.dialects import postgresql

from app import label_images
from app.auth import get_current_user
from app.config import settings
from app.db import get_db
from app.label_images import LabelImages, image_article_number, image_priority, load_label_images
from app.labels import (
    LABEL_HEIGHT,
    LABEL_WIDTH,
    LabelArticle,
    LabelError,
    article_search_statement,
    label_snapshot,
    latest_label_snapshot,
    render_labels_pdf,
    search_label_articles,
    selected_label_articles,
    text_layout,
)
from app.main import app
from app.microsoft_graph import DriveFileEntry, DriveItemRef
from app.routes import labels as routes

USER = {"oid": "label-test-user", "name": "Test", "email": "test@example.com", "roles": ["user"]}


def article(number="020.020.1850", **changes):
    values = {
        "id": uuid.uuid4(),
        "number": number,
        "name": "Artikelname",
        "matchcode": "DSAC 833, 250",
        "short_text": "Winkelprofil Aluminium pulverbeschichtet schwarz 8 mm 250 cm",
        "group": "Profile / Winkelprofile",
    }
    return LabelArticle(**(values | changes))


def row(item):
    return SimpleNamespace(
        id=item.id,
        article_number=item.number,
        article_name=item.name,
        data={
            "Referenz (Matchcode)": item.matchcode,
            "Kurzbeschreibung": item.short_text,
            "Hauptgruppe": "Profile",
            "Untergruppe": "Winkelprofile",
        },
    )


def compile_sql(statement):
    return str(
        statement.compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    )


def test_source_fields_preserve_number_and_short_description_instead_of_name():
    item = article(short_text="Fugenbrett 245 × 95 mm", name="Abweichender Artikelname")
    mapped = LabelArticle.from_row(row(item))
    assert mapped.number == "020.020.1850"
    assert mapped.short_text == "Fugenbrett 245 × 95 mm"
    assert mapped.matchcode == "DSAC 833, 250"
    assert mapped.group == "Profile / Winkelprofile"
    missing = row(item)
    missing.data = {}
    assert LabelArticle.from_row(missing).short_text == ""
    assert LabelArticle.from_row(missing).matchcode == ""


@pytest.mark.parametrize(
    "key", ["Kurzbeschreibung", "weclapp Kurzbeschreibung", "Kurztext I", "shortDescription1"]
)
def test_export_field_aliases(key):
    source = row(article())
    source.data = {key: "Fliesenschwamm, 170 mm", "Matchcode": "T 309"}
    result = LabelArticle.from_row(source)
    assert result.short_text == "Fliesenschwamm, 170 mm"
    assert result.matchcode == "T 309"


@pytest.mark.parametrize(
    "field,needle",
    [
        ("article", "article_number"),
        ("matchcode", "Referenz (Matchcode)"),
        ("group", "Untergruppe"),
    ],
)
def test_search_restricts_to_pinned_snapshot_and_requested_field(field, needle):
    snapshot_id = uuid.uuid4()
    sql = compile_sql(article_search_statement(snapshot_id, field, "DSAC%_"))
    assert str(snapshot_id) in sql and needle in sql
    assert "ESCAPE '/'" in sql and "DSAC/%%/_" in sql
    if field == "matchcode":
        assert "article_name ILIKE" not in sql


def test_group_code_filters_hierarchical_number_prefix():
    sql = compile_sql(article_search_statement(uuid.uuid4(), "group", "020.020"))
    assert "020.020." in sql and "article_number LIKE" in sql


@pytest.mark.parametrize("field,query", [("bad", "x"), ("article", " "), ("article", "x" * 201)])
def test_invalid_search_is_not_an_unbounded_export(field, query):
    with pytest.raises(LabelError):
        article_search_statement(uuid.uuid4(), field, query)


def test_latest_and_explicit_snapshots_are_complete_and_tenant_scoped():
    db = MagicMock()
    db.scalars.return_value.first.return_value = "snapshot"
    assert latest_label_snapshot(db) == "snapshot"
    sql = compile_sql(db.scalars.call_args.args[0])
    assert "'complete'" in sql and settings.weclapp_tenant.strip() in sql
    assert "created_at DESC" in sql
    sid = uuid.uuid4()
    assert label_snapshot(db, sid) == "snapshot"
    assert str(sid) in compile_sql(db.scalars.call_args.args[0])


def test_search_returns_full_count_and_caps_displayed_rows():
    db = MagicMock()
    db.scalar.return_value = 700
    db.scalars.return_value.all.return_value = [row(article())]
    found, count = search_label_articles(db, uuid.uuid4(), "matchcode", "DSAC")
    assert count == 700 and len(found) == 1
    assert "LIMIT 100" in compile_sql(db.scalars.call_args.args[0])
    search_label_articles(db, uuid.uuid4(), "matchcode", "DSAC", page=3)
    assert "OFFSET 200" in compile_sql(db.scalars.call_args.args[0])


def test_selection_rechecks_snapshot_query_and_every_id():
    db = MagicMock()
    one = article()
    db.scalars.return_value.all.return_value = [row(one)]
    sid = uuid.uuid4()
    selected = selected_label_articles(db, sid, "article", "020", [one.id, one.id])
    assert len(selected) == 1
    sql = compile_sql(db.scalars.call_args.args[0])
    assert str(one.id) in sql and str(sid) in sql and "020" in sql
    with pytest.raises(LabelError, match="Auswahl passt"):
        selected_label_articles(db, sid, "article", "020", [one.id, uuid.uuid4()])


@pytest.mark.parametrize("ids", [[], [uuid.uuid4() for _ in range(501)]])
def test_selection_size_is_checked_before_database_query(ids):
    db = MagicMock()
    with pytest.raises(LabelError):
        selected_label_articles(db, uuid.uuid4(), "article", "020", ids)
    db.scalars.assert_not_called()


def test_pdf_has_two_individual_actual_size_pages_per_product():
    articles = [article(), article("010.010.0010", matchcode="NWS Grip")]
    result = render_labels_pdf(articles)
    pdf = PdfReader(io.BytesIO(result.content))
    assert len(pdf.pages) == 4
    for page in pdf.pages:
        assert float(page.mediabox.width) == pytest.approx(LABEL_WIDTH, abs=0.001)
        assert float(page.mediabox.height) == pytest.approx(LABEL_HEIGHT, abs=0.001)
    assert pdf.pages[0].extract_text().strip() == "020.020.1850"
    assert pdf.pages[2].extract_text().strip() == "010.010.0010"
    assert "DSAC 833, 250" in pdf.pages[1].extract_text()
    assert "NWS Grip" in pdf.pages[3].extract_text()
    assert pdf.trailer["/Root"]["/ViewerPreferences"]["/PrintScaling"] == "/None"
    assert pdf.trailer["/Root"]["/ViewerPreferences"]["/Duplex"] == "/Simplex"


def test_missing_texts_and_corrupt_image_leave_fields_free():
    item = article(matchcode="", short_text="")
    result = render_labels_pdf([item], {item.number: b"not an image"})
    assert result.images_used == 0
    assert PdfReader(io.BytesIO(result.content)).pages[1].extract_text().strip() == ""


def test_image_is_embedded_and_source_bytes_stay_unchanged():
    data = io.BytesIO()
    Image.new("RGB", (20, 20), "black").save(data, format="PNG")
    source = data.getvalue()
    result = render_labels_pdf([article()], {"020.020.1850": source})
    assert result.images_used == 1 and data.getvalue() == source
    pdf = PdfReader(io.BytesIO(result.content))
    assert len(pdf.pages[1].images) == 1


def test_long_text_is_marked_and_truncated_without_tiny_type():
    item = article(short_text="Haftgrundierung für saugende Untergründe. " * 20)
    size, lines, shortened = text_layout(item.short_text)
    assert size >= 5.75 and len(lines) == 4 and shortened and lines[-1].endswith("...")
    assert item.text_shortened
    result = render_labels_pdf([item])
    assert result.shortened_numbers == (item.number,)


@pytest.mark.parametrize("number", ["", "中文", "A" * 60])
def test_unprintable_barcodes_fail_instead_of_changing_the_number(number):
    with pytest.raises(LabelError):
        render_labels_pdf([article(number)])


def test_oversize_matchcode_is_not_silently_clipped():
    with pytest.raises(LabelError, match="Matchcode"):
        render_labels_pdf([article(matchcode="M" * 100)])


def test_image_filename_matching_is_exact_and_drawing_preferred():
    wanted = {"020.020.1850"}
    assert image_article_number("020.020.1850-1.JPG", wanted) == "020.020.1850"
    assert image_article_number("020.020.18501-1.JPG", wanted) is None
    assert image_article_number("prefix020.020.1850-1.JPG", wanted) is None
    assert image_article_number("020.020.1850.pdf", wanted) is None
    assert image_priority("Strichzeichnung/020.020.1850-1.JPG") < image_priority(
        "Farben/020.020.1850-1.JPG"
    )
    assert image_priority("020.020.1850-2.JPG") < image_priority("020.020.1850-1.JPG")


def test_local_lookup_recursive_with_exclusions_and_no_path_escape(tmp_path, monkeypatch):
    directory = tmp_path / "images"
    drawing = directory / "Bilder PL Strichzeichnung umbenannt"
    drawing.mkdir(parents=True)
    (directory / "020.020.1850-1.JPG").write_bytes(b"photo")
    (drawing / "020.020.1850-1.JPG").write_bytes(b"drawing")
    outside = tmp_path / "outside.jpg"
    outside.write_bytes(b"outside")
    (directory / "010.010.0010-1.JPG").symlink_to(outside)
    monkeypatch.setattr(settings, "label_images_dir", str(directory))
    monkeypatch.setattr(settings, "label_images_sharepoint_url", "")
    monkeypatch.setattr(settings, "label_images_excluded_articles", ["020.020.1860"])
    images = load_label_images(
        MagicMock(), "user", ["020.020.1850", "010.010.0010", "020.020.1860"]
    )
    assert images.get("020.020.1850") == b"drawing"
    assert images.get("010.010.0010") is None
    assert images.get("020.020.1860") is None


def test_sharepoint_uses_delegated_user_token_and_recurses(monkeypatch):
    monkeypatch.setattr(settings, "label_images_dir", "")
    monkeypatch.setattr(
        settings, "label_images_sharepoint_url", "https://example.sharepoint.com/folder"
    )
    monkeypatch.setattr(settings, "label_images_excluded_articles", [])
    token = MagicMock(return_value="delegated-token")
    monkeypatch.setattr(label_images, "get_graph_access_token", token)
    folder = DriveItemRef("drive", "folder", "Bilder")
    monkeypatch.setattr(
        label_images, "resolve_sharepoint_folder_url", MagicMock(return_value=folder)
    )
    entry = DriveFileEntry("020.020.1850-2.JPG", "drive", "drawing", 50)
    listing = MagicMock(return_value=[entry])
    monkeypatch.setattr(label_images, "list_folder_files", listing)
    download = MagicMock(return_value=b"image")
    monkeypatch.setattr(label_images, "download_drive_item", download)
    db = MagicMock()
    images = load_label_images(db, "signed-in-user", ["020.020.1850"])
    token.assert_called_once_with(db, "signed-in-user")
    listing.assert_called_once_with(folder, token="delegated-token", recursive=True)
    assert images["020.020.1850"] == b"image"
    download.assert_called_once_with(entry, token="delegated-token")


def test_unavailable_sharepoint_does_not_block_pdf(monkeypatch):
    monkeypatch.setattr(settings, "label_images_dir", "")
    monkeypatch.setattr(
        settings, "label_images_sharepoint_url", "https://example.sharepoint.com/folder"
    )
    monkeypatch.setattr(
        label_images, "get_graph_access_token", MagicMock(side_effect=label_images.NoGraphToken)
    )
    images = load_label_images(MagicMock(), "user", ["020.020.1850"])
    assert images.warnings and render_labels_pdf([article()], images).images_used == 0


@pytest.fixture
def client(monkeypatch):
    snapshot = SimpleNamespace(id=uuid.uuid4(), created_at=datetime.now(UTC))
    monkeypatch.setattr(routes, "latest_label_snapshot", lambda db: snapshot)
    monkeypatch.setattr(
        routes, "label_snapshot", lambda db, sid: snapshot if sid == snapshot.id else None
    )
    app.dependency_overrides[get_current_user] = lambda: USER
    app.dependency_overrides[get_db] = lambda: MagicMock()
    instance = TestClient(app, follow_redirects=False)
    try:
        yield instance, snapshot
    finally:
        instance.close()
        app.dependency_overrides.clear()


def test_page_empty_state_and_no_implicit_full_catalogue_export(client, monkeypatch):
    browser, _ = client
    search = MagicMock()
    monkeypatch.setattr(routes, "search_label_articles", search)
    response = browser.get("/etiketten")
    assert response.status_code == 200
    assert "Artikel suchen" in response.text and "57 × 19 mm" in response.text
    search.assert_not_called()
    monkeypatch.setattr(routes, "latest_label_snapshot", lambda db: None)
    assert "Noch keine Artikeldaten" in browser.get("/etiketten").text


def test_results_escape_source_data_and_include_selection_and_truncation(client, monkeypatch):
    browser, _ = client
    item = article(matchcode='<script>alert("x")</script>', short_text="Grundierung " * 100)
    monkeypatch.setattr(routes, "search_label_articles", lambda *a, **kw: ([item], 700))
    response = browser.get("/etiketten", params={"field": "matchcode", "q": "DSAC"})
    assert response.status_code == 200
    assert str(item.id) in response.text and 'name="article_ids"' in response.text
    assert '<script>alert("x")</script>' not in response.text
    assert "Text wird gekürzt" in response.text and "Seite 1 von 7" in response.text
    assert "Weiter" in response.text and "beim Blättern erhalten" in response.text


def test_download_returns_pdf_attachment_and_uses_selected_snapshot(client, monkeypatch):
    browser, snapshot = client
    item = article()
    selection = MagicMock(return_value=[item])
    monkeypatch.setattr(routes, "selected_label_articles", selection)
    monkeypatch.setattr(routes, "load_label_images", lambda *a: LabelImages())
    response = browser.post(
        "/etiketten/pdf",
        data={
            "snapshot_id": str(snapshot.id),
            "field": "article",
            "q": item.number,
            "article_ids": str(item.id),
        },
    )
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["content-disposition"].startswith("attachment;")
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-label-pages"] == "2"
    assert len(PdfReader(io.BytesIO(response.content)).pages) == 2
    assert selection.call_args.args[1:] == (snapshot.id, "article", item.number, [item.id])


def test_removed_or_other_tenant_snapshot_cannot_export(client, monkeypatch):
    browser, _ = client
    selection = MagicMock()
    monkeypatch.setattr(routes, "selected_label_articles", selection)
    response = browser.post(
        "/etiketten/pdf",
        data={
            "snapshot_id": str(uuid.uuid4()),
            "field": "article",
            "q": "020",
            "article_ids": str(uuid.uuid4()),
        },
    )
    assert response.status_code == 409 and "erneut suchen" in response.text
    selection.assert_not_called()


def test_empty_selection_returns_explanation(client):
    browser, snapshot = client
    response = browser.post(
        "/etiketten/pdf",
        data={
            "snapshot_id": str(snapshot.id),
            "field": "article",
            "q": "020",
        },
    )
    assert response.status_code == 400 and "mindestens einen Artikel" in response.text


def test_both_routes_require_login_and_user_role():
    browser = TestClient(app, follow_redirects=False)
    try:
        assert browser.get("/etiketten").status_code == 302
        assert browser.post("/etiketten/pdf").status_code == 302
        app.dependency_overrides[get_current_user] = lambda: USER | {"roles": []}
        assert browser.get("/etiketten").status_code == 403
        assert browser.post("/etiketten/pdf").status_code == 403
    finally:
        app.dependency_overrides.clear()


def test_browser_library_url_is_resolved_relative_to_graph_library_root():
    from app.label_images import _folder_url_for_graph

    browser_url = (
        "https://prosemaag.sharepoint.com/sites/ProsemaAG/Freigegebene%20Dokumente/"
        "03_Lieferanten/D/Dural/Bilder%20Preisliste"
    )
    assert _folder_url_for_graph(browser_url) == (
        "https://prosemaag.sharepoint.com/sites/ProsemaAG/"
        "03_Lieferanten/D/Dural/Bilder%20Preisliste"
    )
    sharing_url = "https://prosemaag.sharepoint.com/:f:/s/ProsemaAG/abc"
    assert _folder_url_for_graph(sharing_url) == sharing_url
