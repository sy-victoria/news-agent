"""Create a new auditable capture after removing clearly identified page UI lines."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from datetime import date
from pathlib import Path

from bs4 import BeautifulSoup, NavigableString

from .article_filter import clean_article_paragraphs
from .episode import file_sha256, validate_source_artifacts


def visible_publication_evidence(html_text: str, published: str) -> str:
    """Accept a corrected ISO date only when printed near the article heading."""
    day = date.fromisoformat(published)
    soup = BeautifulSoup(html_text, "html.parser")
    heading = soup.find("h1")
    if heading is None:
        raise ValueError("Publication correction requires a visible article heading")
    nearby = " ".join(str(node).strip() for node in heading.next_elements
                      if isinstance(node, NavigableString) and str(node).strip())[:700]
    choices = (f"{day.day} {day.strftime('%B')} {day.year}",
               f"{day.strftime('%B')} {day.day}, {day.year}",
               day.isoformat())
    match = next((value for value in choices if value in nearby), None)
    if match is None:
        # Some article layouts place the visible publication box after the
        # entire article in DOM order, although it appears beside the heading.
        for label in soup.find_all(["h2", "h3", "h4", "strong"]):
            if label.get_text(" ", strip=True).casefold() not in {"published", "publication date"}:
                continue
            box = label.parent
            visible = box.get_text(" ", strip=True)[:200] if box else ""
            match = next((value for value in choices if value in visible), None)
            if match:
                break
    if match is None:
        raise ValueError("Corrected publication date is not visible near the article heading")
    return match


def reprocess_saved_capture(snapshot_path: Path, output_dir: Path,
                            *, published: str | None = None) -> dict:
    """Derive a separate candidate from a saved page, never modifying its original."""
    snapshot_path, output_dir = snapshot_path.resolve(), output_dir.resolve()
    snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
    html = snapshot_path.with_suffix(".html")
    png = snapshot_path.with_suffix(".png")
    if snapshot.get("method") not in {"http", "browser"}:
        raise ValueError("Only article captures can be cleaned this way")
    if snapshot.get("id") != snapshot_path.stem:
        raise ValueError("Snapshot ID differs from filename")
    validate_source_artifacts(html, file_sha256(html))
    original_html = html.read_bytes().decode("utf-8")
    if hashlib.sha256((snapshot["url"] + original_html).encode("utf-8")).hexdigest()[:16] != snapshot["id"]:
        raise ValueError("Saved article URL and HTML do not match the snapshot ID")
    cleaned, removed = clean_article_paragraphs(snapshot["paragraphs"])
    date_evidence = None
    if published is not None:
        if published == snapshot.get("published"):
            raise ValueError("Corrected publication date must differ from the original")
        date_evidence = visible_publication_evidence(original_html, published)
    if not removed and date_evidence is None:
        raise ValueError("No known UI passages or supported publication correction found")
    if len(cleaned) < (1 if date_evidence else 2) or sum(len(item["text"]) for item in cleaned) < 200:
        raise ValueError("Cleanup would leave too little article text")
    if output_dir.exists():
        raise FileExistsError(f"Output directory already exists: {output_dir}")
    output_dir.mkdir(parents=True)
    for source in (html, png):
        shutil.copy2(source, output_dir / source.name)
        if file_sha256(source) != file_sha256(output_dir / source.name):
            raise ValueError(f"Capture changed while copying: {source}")
    revised = {**snapshot, "paragraphs": cleaned,
               "derived_from_json_sha256": file_sha256(snapshot_path),
               "removed_ui_passage_ids": removed}
    if date_evidence is not None:
        revised["original_published"] = snapshot.get("published")
        revised["published"] = published
        revised["visible_publication_evidence"] = date_evidence
    new_json = output_dir / snapshot_path.name
    new_json.write_text(json.dumps(revised, ensure_ascii=False, indent=2), encoding="utf-8")
    validate_source_artifacts(output_dir / html.name, file_sha256(html))
    return {"snapshot": str(new_json), "original_json_sha256": revised["derived_from_json_sha256"],
            "new_json_sha256": file_sha256(new_json), "removed_ui_passage_ids": removed,
            "retained_passages": len(cleaned), "published": revised.get("published"),
            "visible_publication_evidence": date_evidence}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--published", help="ISO date visibly printed near the article heading")
    args = parser.parse_args()
    print(json.dumps(reprocess_saved_capture(args.snapshot, args.output_dir,
                                             published=args.published), ensure_ascii=False))


if __name__ == "__main__":
    main()
