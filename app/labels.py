"""Read-only article search and 57 x 19 mm warehouse label PDFs."""

from __future__ import annotations

import io
import re
import unicodedata
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from PIL import Image, ImageChops, UnidentifiedImageError
from reportlab.graphics.barcode.code128 import Code128
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen.canvas import Canvas
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import ArticleSnapshot, ArticleSnapshotRow

LABEL_WIDTH = 57 * mm
LABEL_HEIGHT = 19 * mm
MAX_LABEL_ARTICLES = 500
LABEL_SEARCH_PAGE_SIZE = 100
SEARCH_FIELDS = {"article": "Artikelnummer", "matchcode": "Matchcode", "group": "Warengruppe"}
MATCHCODE_KEYS = ("Referenz (Matchcode)", "Matchcode", "matchCode")
SHORT_TEXT_KEYS = (
    "Kurzbeschreibung",
    "weclapp Kurzbeschreibung",
    "Kurztext I",
    "Kurztext 1",
    "shortDescription1",
)
GROUP_KEYS = ("Hauptgruppe", "Untergruppe", "Kategorie", "Warengruppe")


class LabelError(ValueError):
    """A label request cannot be fulfilled without silently changing its content."""


def label_text(value: object) -> str:
    return " ".join(unicodedata.normalize("NFC", str(value or "")).split())


def _first_text(data: dict, keys: tuple[str, ...]) -> str:
    return next((label_text(data.get(key)) for key in keys if label_text(data.get(key))), "")


@dataclass(frozen=True)
class LabelArticle:
    id: uuid.UUID
    number: str
    name: str
    matchcode: str
    short_text: str
    group: str

    @classmethod
    def from_row(cls, row: ArticleSnapshotRow) -> LabelArticle:
        data = row.data or {}
        group = " / ".join(
            dict.fromkeys(
                label_text(data.get(key)) for key in GROUP_KEYS if label_text(data.get(key))
            )
        )
        return cls(
            id=row.id,
            number=label_text(row.article_number),
            name=label_text(row.article_name),
            matchcode=_first_text(data, MATCHCODE_KEYS),
            short_text=_first_text(data, SHORT_TEXT_KEYS),
            group=group,
        )

    @property
    def text_shortened(self) -> bool:
        return text_layout(self.short_text)[2]


def latest_label_snapshot(db: Session) -> ArticleSnapshot | None:
    return db.scalars(
        select(ArticleSnapshot)
        .where(
            ArticleSnapshot.status == "complete",
            ArticleSnapshot.weclapp_tenant == settings.weclapp_tenant.strip(),
        )
        .order_by(ArticleSnapshot.created_at.desc())
        .limit(1)
    ).first()


def label_snapshot(db: Session, snapshot_id: uuid.UUID) -> ArticleSnapshot | None:
    return db.scalars(
        select(ArticleSnapshot).where(
            ArticleSnapshot.id == snapshot_id,
            ArticleSnapshot.status == "complete",
            ArticleSnapshot.weclapp_tenant == settings.weclapp_tenant.strip(),
        )
    ).first()


def article_search_statement(snapshot_id: uuid.UUID, field: str, query: str):
    if field not in SEARCH_FIELDS:
        raise LabelError("Bitte nach Artikelnummer, Matchcode oder Warengruppe suchen.")
    query = query.strip()
    if not query or len(query) > 200:
        raise LabelError("Bitte einen Suchbegriff mit 1 bis 200 Zeichen eingeben.")
    stmt = select(ArticleSnapshotRow).where(ArticleSnapshotRow.snapshot_id == snapshot_id)
    # Autoescape treats %, _ and escape characters as literal search input.
    if field == "article":
        condition = ArticleSnapshotRow.article_number.icontains(query, autoescape=True)
    else:
        keys = MATCHCODE_KEYS if field == "matchcode" else GROUP_KEYS
        conditions = [
            ArticleSnapshotRow.data[key].astext.icontains(query, autoescape=True) for key in keys
        ]
        if field == "group" and re.fullmatch(r"\d{3}(?:\.\d{3})?", query):
            conditions.append(ArticleSnapshotRow.article_number.startswith(query + "."))
        condition = or_(*conditions)
    return stmt.where(condition)


def search_label_articles(
    db: Session,
    snapshot_id: uuid.UUID,
    field: str,
    query: str,
    *,
    page: int = 1,
) -> tuple[list[LabelArticle], int]:
    stmt = article_search_statement(snapshot_id, field, query)
    total = int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    pages = max(1, (total + LABEL_SEARCH_PAGE_SIZE - 1) // LABEL_SEARCH_PAGE_SIZE)
    page = min(max(1, page), pages)
    rows = db.scalars(
        stmt.order_by(
            ArticleSnapshotRow.article_number,
            ArticleSnapshotRow.position,
        )
        .offset((page - 1) * LABEL_SEARCH_PAGE_SIZE)
        .limit(LABEL_SEARCH_PAGE_SIZE)
    ).all()
    return [LabelArticle.from_row(row) for row in rows], total


def selected_label_articles(
    db: Session,
    snapshot_id: uuid.UUID,
    field: str,
    query: str,
    ids: Sequence[uuid.UUID],
) -> list[LabelArticle]:
    unique_ids = set(ids)
    if not unique_ids:
        raise LabelError("Bitte mindestens einen Artikel auswählen.")
    if len(unique_ids) > MAX_LABEL_ARTICLES:
        raise LabelError(f"Bitte höchstens {MAX_LABEL_ARTICLES} Artikel pro PDF auswählen.")
    stmt = (
        article_search_statement(snapshot_id, field, query)
        .where(
            ArticleSnapshotRow.id.in_(unique_ids),
        )
        .order_by(ArticleSnapshotRow.article_number, ArticleSnapshotRow.position)
    )
    rows = db.scalars(stmt).all()
    if {row.id for row in rows} != unique_ids:
        raise LabelError("Die Auswahl passt nicht mehr zur Suche. Bitte erneut suchen.")
    return [LabelArticle.from_row(row) for row in rows]


def _wrap(text: str, size: float) -> list[str]:
    lines: list[str] = []
    line = ""
    for word in label_text(text).split():
        if line and stringWidth(f"{line} {word}", "Helvetica", size) > 35 * mm:
            lines.append(line)
            line = ""
        if line:
            line += " "
        for char in word:
            if stringWidth(line + char, "Helvetica", size) > 35 * mm:
                lines.append(line)
                line = ""
            line += char
    if line:
        lines.append(line)
    return lines


def text_layout(text: str) -> tuple[float, list[str], bool]:
    size = 7.0
    while size > 5.75 and len(_wrap(text, size)) > 4:
        size -= 0.25
    lines = _wrap(text, size)
    shortened = len(lines) > 4
    if shortened:
        lines = lines[:4]
        tail = lines[-1].rstrip()
        while tail and stringWidth(tail + "...", "Helvetica", size) > 35 * mm:
            tail = tail[:-1]
        lines[-1] = tail.rstrip() + "..."
    return size, lines, shortened


def _draw_product_image(canvas: Canvas, data: bytes) -> bool:
    if len(data) > 20 * 1024 * 1024:
        return False
    try:
        with Image.open(io.BytesIO(data)) as original:
            if original.width * original.height > 25_000_000:
                return False
            # Composite transparency for PDF printing; source files stay unchanged.
            rgba = original.convert("RGBA")
            image = Image.new("RGB", rgba.size, "white")
            image.paste(rgba, mask=rgba.getchannel("A"))
        difference = ImageChops.difference(image, Image.new("RGB", image.size, "white"))
        bbox = difference.convert("L").point(lambda v: 255 if v > 45 else 0).getbbox()
        if bbox is None:
            return False
        left, top, right, bottom = bbox
        width, height = right - left, bottom - top
        scale = min(14 * mm / width, 14 * mm / height)
        x = 2 * mm + (14 * mm - width * scale) / 2
        y = 2.5 * mm + (14 * mm - height * scale) / 2
        reader = ImageReader(image)
        canvas.saveState()
        try:
            clip = canvas.beginPath()
            clip.rect(x, y, width * scale, height * scale)
            canvas.clipPath(clip, stroke=0, fill=0)
            canvas.drawImage(
                reader,
                x - left * scale,
                y - (image.height - bottom) * scale,
                width=image.width * scale,
                height=image.height * scale,
            )
        finally:
            canvas.restoreState()
        return True
    except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError):
        return False


@dataclass(frozen=True)
class LabelPdf:
    content: bytes
    articles: int
    images_used: int
    shortened_numbers: tuple[str, ...]


def render_labels_pdf(
    articles: Sequence[LabelArticle],
    images: Mapping[str, bytes] | None = None,
) -> LabelPdf:
    if not articles or len(articles) > MAX_LABEL_ARTICLES:
        raise LabelError(f"Bitte zwischen 1 und {MAX_LABEL_ARTICLES} Artikeln auswählen.")
    stream = io.BytesIO()
    canvas = Canvas(stream, pagesize=(LABEL_WIDTH, LABEL_HEIGHT), pageCompression=1)
    canvas.setTitle("Prosema Lageretiketten - 57 x 19 mm")
    canvas.setAuthor("Prosema Tools")
    # PDF viewers should suggest actual-size printing and simplex.
    canvas.setViewerPreference("PrintScaling", "None")
    canvas.setViewerPreference("Duplex", "Simplex")
    images_used = 0
    shortened: list[str] = []
    for index, article in enumerate(articles):
        if not article.number or any(not 32 <= ord(char) <= 126 for char in article.number):
            raise LabelError(f"Artikelnummer {article.number!r} ist für Code 128 nicht geeignet.")
        barcode = Code128(
            article.number,
            barWidth=0.254 * mm,
            barHeight=10 * mm,
            quiet=True,
            humanReadable=False,
        )
        if barcode.width > 53 * mm:
            raise LabelError(f"Der Barcode für {article.number} ist für 57 mm zu breit.")
        canvas.bookmarkPage(f"article-{index}")
        canvas.addOutlineEntry(article.number, f"article-{index}")
        barcode.drawOn(canvas, (LABEL_WIDTH - barcode.width) / 2, 6 * mm)
        canvas.setFont("Helvetica-Bold", 10)
        canvas.drawCentredString(LABEL_WIDTH / 2, 2.1 * mm, article.number)
        canvas.showPage()

        image_data = (images or {}).get(article.number)
        if image_data and _draw_product_image(canvas, image_data):
            images_used += 1
        canvas.setLineWidth(0.35)
        canvas.line(18 * mm, 2.5 * mm, 18 * mm, 16.5 * mm)
        match_size = 8.0
        while (
            match_size > 5.75
            and stringWidth(
                article.matchcode,
                "Helvetica-Bold",
                match_size,
            )
            > 35 * mm
        ):
            match_size -= 0.25
        if stringWidth(article.matchcode, "Helvetica-Bold", match_size) > 35 * mm:
            raise LabelError(f"Der Matchcode für {article.number} ist für das Etikett zu lang.")
        canvas.setFont("Helvetica-Bold", match_size)
        canvas.drawString(20 * mm, 14.1 * mm, article.matchcode)
        size, lines, was_shortened = text_layout(article.short_text)
        if was_shortened:
            shortened.append(article.number)
        canvas.setFont("Helvetica", size)
        for line_index, line in enumerate(lines):
            canvas.drawString(20 * mm, (10.5 - line_index * 2.7) * mm, line)
        canvas.showPage()
    canvas.save()
    return LabelPdf(stream.getvalue(), len(articles), images_used, tuple(shortened))
