"""Create a new auditable capture after removing clearly identified page UI lines."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from pathlib import Path

from .article_filter import clean_article_paragraphs
from .episode import file_sha256, validate_source_artifacts


def reprocess_saved_capture(snapshot_path: Path, output_dir: Path) -> dict:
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
    if hashlib.sha256((snapshot["url"] + html.read_text(encoding="utf-8")).encode("utf-8")).hexdigest()[:16] != snapshot["id"]:
        raise ValueError("Saved article URL and HTML do not match the snapshot ID")
    cleaned, removed = clean_article_paragraphs(snapshot["paragraphs"])
    if not removed:
        raise ValueError("No known UI passages found; keep the original capture")
    if len(cleaned) < 2 or sum(len(item["text"]) for item in cleaned) < 200:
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
    new_json = output_dir / snapshot_path.name
    new_json.write_text(json.dumps(revised, ensure_ascii=False, indent=2), encoding="utf-8")
    validate_source_artifacts(output_dir / html.name, file_sha256(html))
    return {"snapshot": str(new_json), "original_json_sha256": revised["derived_from_json_sha256"],
            "new_json_sha256": file_sha256(new_json), "removed_ui_passage_ids": removed,
            "retained_passages": len(cleaned)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(reprocess_saved_capture(args.snapshot, args.output_dir), ensure_ascii=False))


if __name__ == "__main__":
    main()
