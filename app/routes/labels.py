"""Warehouse labels: search, select and download a separate page per label."""

from __future__ import annotations

import uuid
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session

from app.auth import SessionUser, require_user
from app.config import settings
from app.db import get_db
from app.label_images import load_label_images
from app.labels import (
    LABEL_SEARCH_PAGE_SIZE,
    MAX_LABEL_ARTICLES,
    SEARCH_FIELDS,
    LabelError,
    label_snapshot,
    latest_label_snapshot,
    render_labels_pdf,
    search_label_articles,
    selected_label_articles,
)
from app.snapshots import format_snapshot_timestamp

router = APIRouter()


def _page(
    request: Request,
    user: SessionUser,
    db: Session,
    *,
    field: str = "article",
    query: str = "",
    page: int = 1,
    error: str = "",
    status_code: int = 200,
) -> HTMLResponse:
    snapshot = latest_label_snapshot(db)
    articles, total = [], 0
    if snapshot and query.strip() and not error:
        try:
            articles, total = search_label_articles(db, snapshot.id, field, query, page=page)
        except LabelError as exc:
            error, status_code = str(exc), 400
    pages = max(1, (total + LABEL_SEARCH_PAGE_SIZE - 1) // LABEL_SEARCH_PAGE_SIZE)
    page = min(max(1, page), pages)

    def page_url(number: int) -> str:
        return "/etiketten?" + urlencode({"field": field, "q": query, "page": number})

    context = {
        "user": user,
        "snapshot": snapshot,
        "articles": articles,
        "total": total,
        "search_fields": SEARCH_FIELDS,
        "field": field,
        "query": query,
        "error": error,
        "max_articles": MAX_LABEL_ARTICLES,
        "format_timestamp": format_snapshot_timestamp,
        "page": page,
        "pages": pages,
        "first_result": (page - 1) * LABEL_SEARCH_PAGE_SIZE + 1,
        "last_result": min(page * LABEL_SEARCH_PAGE_SIZE, total),
        "previous_url": page_url(page - 1) if page > 1 else "",
        "next_url": page_url(page + 1) if page < pages else "",
        "images_configured": bool(
            settings.label_images_dir.strip() or settings.label_images_sharepoint_url.strip()
        ),
    }
    return request.app.state.templates.TemplateResponse(
        request,
        "labels.html",
        context,
        status_code=status_code,
        headers={"Cache-Control": "no-store"},
    )


@router.get("/etiketten", response_class=HTMLResponse)
def labels_page(
    request: Request,
    field: str = "article",
    q: str = "",
    page: int = 1,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    return _page(request, user, db, field=field, query=q, page=page)


@router.post("/etiketten/pdf")
def labels_pdf(
    request: Request,
    snapshot_id: uuid.UUID = Form(...),
    field: str = Form(...),
    q: str = Form(...),
    article_ids: list[uuid.UUID] = Form(default=[]),
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> Response:
    snapshot = label_snapshot(db, snapshot_id)
    if snapshot is None:
        return _page(
            request,
            user,
            db,
            field=field,
            query=q,
            status_code=409,
            error="Der Artikelstand ist nicht mehr verfügbar. Bitte erneut suchen.",
        )
    try:
        articles = selected_label_articles(db, snapshot.id, field, q, article_ids)
        images = load_label_images(db, user["oid"], [article.number for article in articles])
        pdf = render_labels_pdf(articles, images)
    except LabelError as exc:
        return _page(request, user, db, field=field, query=q, error=str(exc), status_code=400)

    # The response is a download, with no persisted PDF containing shared article data.
    filename = "Prosema_Lageretiketten_57x19mm.pdf"
    return Response(
        pdf.content,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
            "X-Label-Pages": str(pdf.articles * 2),
            "X-Label-Images": str(pdf.images_used),
            "X-Label-Shortened": str(len(pdf.shortened_numbers)),
            "X-Label-Image-Warnings": str(len(images.warnings)),
        },
    )
