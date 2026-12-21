"""Upgrade a saved legacy PDF capture without changing its original artifacts."""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import shutil
import tempfile
from pathlib import Path

from bs4 import BeautifulSoup

from .research_tools import validate_pdf_capture


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def migrate(source_dir: Path, source_id: str, output_dir: Path) -> dict:
    if not re.fullmatch(r"[0-9a-f]{16}", source_id):
        raise ValueError("Source ID must be a 16-character hexadecimal capture ID")
    if output_dir.exists():
        raise FileExistsError("Output capture directory already exists")
    original_json = (source_dir / f"{source_id}.json").read_bytes()
    original_html = (source_dir / f"{source_id}.html").read_bytes()
    snapshot = json.loads(original_json)
    if snapshot.get("method") != "pdf" or snapshot.get("id") != source_id:
        raise ValueError("Expected a matching legacy PDF capture")
    if snapshot.get("pdf_pages_sha256"):
        raise ValueError("Capture already has the current PDF page digest")
    pages = snapshot.get("pdf_pages")
    if type(pages) is not int or not 1 <= pages <= 40:
        raise ValueError("Invalid PDF page count")
    names = [f"{source_id}.png"] + [f"{source_id}-page-{n:03d}.png"
                                       for n in range(2, pages + 1)]
    if snapshot.get("page_images") != names:
        raise ValueError("Legacy page image list differs from the expected pages")
    original_pdf = (source_dir / f"{source_id}.pdf").read_bytes()
    pdf_hash = sha256(original_pdf)
    if snapshot.get("pdf_sha256") != pdf_hash or (
            f'name="source-pdf-sha256" content="{pdf_hash}"'.encode() not in original_html):
        raise ValueError("Original PDF or legacy HTML does not match its recorded digest")
    images = [(source_dir / name).read_bytes() for name in names]
    if any(not data.startswith(b"\x89PNG\r\n\x1a\n") for data in images):
        raise ValueError("A PDF page image is not a PNG")
    extracted = snapshot.get("paragraphs")
    if not isinstance(extracted, list) or not extracted:
        raise ValueError("Legacy capture has no extractable paragraphs")
    article = BeautifulSoup(original_html, "html.parser").select_one('article[data-derived-from="pdf"]')
    old_paragraphs = (article.select("p[data-page]") if article else [])
    actual = [(p.get_text(), p.get("data-page")) for p in old_paragraphs]
    expected = [(p.get("text"), str(p.get("page"))) for p in extracted]
    if actual != expected or any(not re.fullmatch(r"P\d+-\d+", str(p.get("id")))
                                 for p in extracted):
        raise ValueError("Legacy HTML paragraphs differ from saved extraction")
    page_hash = sha256(b"".join(images))
    derived_html = (
        '<html><head><meta name="source-pdf-sha256" content="' + pdf_hash +
        '"><meta name="source-pdf-pages-sha256" content="' + page_hash +
        '"></head><body><article data-derived-from="pdf">' +
        "".join(f'<p data-id="{p["id"]}" data-page="{p["page"]}">'
                f'{html.escape(p["text"])}</p>' for p in extracted) +
        '</article></body></html>')
    derived_id = sha256((snapshot["url"] + derived_html).encode("utf-8"))[:16]
    derived_names = [f"{derived_id}.png"] + [f"{derived_id}-page-{n:03d}.png"
                                               for n in range(2, pages + 1)]
    derived = {**snapshot, "id": derived_id, "page_images": derived_names,
               "pdf_pages_sha256": page_hash, "legacy_source_id": source_id,
               "legacy_json_sha256": sha256(original_json),
               "legacy_html_sha256": sha256(original_html)}
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output_dir.parent) as temporary:
        staging = Path(temporary) / "capture"
        staging.mkdir()
        shutil.copyfile(source_dir / f"{source_id}.pdf", staging / f"{derived_id}.pdf")
        for old_name, new_name in zip(names, derived_names):
            shutil.copyfile(source_dir / old_name, staging / new_name)
        (staging / f"{derived_id}.html").write_text(derived_html, encoding="utf-8")
        (staging / f"{derived_id}.json").write_text(
            json.dumps(derived, ensure_ascii=False, indent=2), encoding="utf-8")
        validate_pdf_capture(derived, staging / f"{derived_id}.html")
        staging.rename(output_dir)
    return {"id": derived_id, "legacy_source_id": source_id,
            "output": str(output_dir), "pages": pages,
            "pdf_sha256": pdf_hash, "pdf_pages_sha256": page_hash,
            "legacy_json_sha256": derived["legacy_json_sha256"]}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-dir", required=True, type=Path)
    parser.add_argument("--source-id", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(migrate(args.source_dir, args.source_id, args.output), ensure_ascii=False))


if __name__ == "__main__":
    main()
