"""Image lookup by exact article-number filename prefix; read-only sources."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit, urlunsplit

import httpx
from sqlalchemy.orm import Session

from app.config import settings
from app.graph_credentials import GraphTokenUnreadable, NoGraphToken, get_graph_access_token
from app.microsoft_graph import (
    DriveFileEntry,
    GraphError,
    download_drive_item,
    list_folder_files,
    resolve_sharepoint_folder_url,
)

logger = logging.getLogger(__name__)
_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png"}
MAX_IMAGE_BYTES = 20 * 1024 * 1024


def _folder_url_for_graph(url: str) -> str:
    # The existing Graph helper resolves paths relative to the default library root.
    # Browser URLs also include the library itself; remove that segment only.
    parsed = urlsplit(url)
    segments = [unquote(part) for part in parsed.path.split("/") if part]
    if (
        len(segments) > 3
        and segments[0] in {"sites", "teams"}
        and segments[2].casefold() in {"freigegebene dokumente", "shared documents", "documents"}
    ):
        path = "/" + "/".join(quote(part, safe="") for part in segments[:2] + segments[3:])
        return urlunsplit((parsed.scheme, parsed.netloc, path, parsed.query, parsed.fragment))
    return url


def image_article_number(filename: str, numbers: set[str]) -> str | None:
    """Never confuse 020.020.1850 with 020.020.18501 or an unrelated prefix."""
    if Path(filename).suffix.casefold() not in _IMAGE_EXTENSIONS:
        return None
    # Prefer the longest number if a legacy number prefixes a current one.
    for number in sorted(numbers, key=len, reverse=True):
        if re.match(re.escape(number) + r"(?=$|[\s_.-])", filename):
            return number
    return None


def image_priority(path: str) -> tuple:
    name = Path(path).name.casefold()
    folded = path.casefold()
    # Folder naming from the existing catalogue takes precedence over photo indices.
    drawing = "strichzeichnung" in folded or re.search(r"-2(?:\s+\d+)?\.", name)
    photo_folder = "farblich umbenannt" in folded
    first = bool(re.search(r"-1\.", name))
    duplicate = bool(re.search(r"-\d+\s+\d+\.", name))
    return (0 if drawing else 1 if photo_folder else 2, duplicate, not first, len(name), path)


class LabelImages(Mapping[str, bytes]):
    """Lazy image reads avoid retaining hundreds of full-resolution source files."""

    def __init__(self) -> None:
        self.local: dict[str, Path] = {}
        self.remote: dict[str, DriveFileEntry] = {}
        self.token = ""
        self.warnings: list[str] = []

    def __iter__(self) -> Iterator[str]:
        return iter(self.local.keys() | self.remote.keys())

    def __len__(self) -> int:
        return len(self.local.keys() | self.remote.keys())

    def __getitem__(self, number: str) -> bytes:
        try:
            if number in self.local:
                path = self.local[number]
                # Resolve links before reading: the configured folder is the only local source.
                root = Path(settings.label_images_dir).expanduser().resolve()
                if not path.resolve().is_relative_to(root) or path.stat().st_size > MAX_IMAGE_BYTES:
                    raise KeyError(number)
                return path.read_bytes()
            if number in self.remote:
                entry = self.remote[number]
                if entry.size > MAX_IMAGE_BYTES:
                    raise KeyError(number)
                return download_drive_item(entry, token=self.token)
        except (OSError, GraphError, httpx.HTTPError):
            logger.warning("Label image unavailable for article %s", number)
        raise KeyError(number)

    def get(self, key: str, default=None):
        try:
            return self[key]
        except KeyError:
            return default


def load_label_images(db: Session, oid: str, numbers: Sequence[str]) -> LabelImages:
    result = LabelImages()
    wanted = set(numbers) - set(settings.label_images_excluded_articles)
    root_text = settings.label_images_dir.strip()
    if root_text:
        root = Path(root_text).expanduser()
        if root.is_dir():
            try:
                for path in sorted(root.rglob("*"), key=lambda p: image_priority(str(p))):
                    if not path.is_file():
                        continue
                    number = image_article_number(path.name, wanted)
                    if number and number not in result.local:
                        result.local[number] = path
            except OSError:
                result.warnings.append("Der Bilderordner konnte nicht vollständig gelesen werden.")
        else:
            result.warnings.append("Der hinterlegte Bilderordner ist nicht erreichbar.")

    url = settings.label_images_sharepoint_url.strip()
    missing = wanted - result.local.keys()
    if url and missing:
        try:
            result.token = get_graph_access_token(db, oid)
            folder = resolve_sharepoint_folder_url(_folder_url_for_graph(url), token=result.token)
            files = list_folder_files(folder, token=result.token, recursive=True)
            for entry in sorted(files, key=lambda e: image_priority(e.name)):
                number = image_article_number(entry.name, missing)
                if number and number not in result.remote and entry.size <= MAX_IMAGE_BYTES:
                    result.remote[number] = entry
        except (NoGraphToken, GraphTokenUnreadable):
            result.warnings.append(
                "SharePoint-Bilder nicht verfügbar. Bitte abmelden und erneut bei Microsoft anmelden."
            )
        except (GraphError, httpx.HTTPError):
            result.warnings.append("SharePoint-Bilder sind momentan nicht erreichbar.")
    if not root_text and not url:
        result.warnings.append("Es ist noch kein zentraler Bilderordner hinterlegt.")
    return result
