"""The saved PDF, page images and derived text must stay linked."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from news_agent.episode import EpisodeStore
from news_agent.delivery import verification_markdown
from news_agent.prepare import prepare_episode
from news_agent.replay import stage_captures
from news_agent.research_tools import capture_pdf_response, validate_pdf_capture
from tests.image_fixture import screenshot_png


PNG = screenshot_png()


def saved_pdf_capture(root: Path) -> tuple[dict, Path]:
    url = "https://agency.example/report.pdf"
    pdf = b"%PDF-1.4\noriginal report fixture"
    digest = hashlib.sha256(pdf).hexdigest()
    page_digest = hashlib.sha256(PNG + PNG).hexdigest()
    html = (f'<html><head><meta name="source-pdf-sha256" content="{digest}">'
            f'<meta name="source-pdf-pages-sha256" content="{page_digest}"></head>'
            '<body><article data-derived-from="pdf"><p data-id="P1-1" data-page="1">'
            'The bridge collapsed on March 26, 2024.</p></article></body></html>')
    source_id = hashlib.sha256((url + html).encode()).hexdigest()[:16]
    path = root / f"{source_id}.html"
    path.write_text(html, encoding="utf-8")
    path.with_suffix(".pdf").write_bytes(pdf)
    path.with_suffix(".png").write_bytes(PNG)
    second = root / f"{source_id}-page-002.png"
    second.write_bytes(PNG)
    snapshot = {"id": source_id, "url": url, "method": "pdf",
                "pdf_sha256": digest, "pdf_pages_sha256": page_digest, "pdf_pages": 2,
                "page_images": [f"{source_id}.png", second.name],
                "paragraphs": [{"id": "P1-1", "text": "The bridge collapsed on March 26, 2024.", "page": 1}]}
    path.with_suffix(".json").write_text(json.dumps(snapshot), encoding="utf-8")
    return snapshot, path


class PdfCaptureTests(unittest.TestCase):
    def test_pdf_response_creates_a_reviewable_page_capture(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            response = Mock()
            response.content = b"%PDF-1.4\nmock source bytes"
            response.url = "https://agency.example/report.pdf"

            def poppler(command, **_options):
                if command[0] == "pdfinfo":
                    return SimpleNamespace(stdout="Pages: 2\n")
                if command[0] == "pdftotext":
                    page = int(command[command.index("-f") + 1])
                    return SimpleNamespace(stdout=(
                        "On March 26, 2024, a vessel struck the bridge.\n"
                        "The bridge collapsed into the river.\n"
                        if page == 1 else "Recovery operations continued on March 27.\n"))
                if command[0] == "pdftoppm":
                    Path(command[-1] + ".png").write_bytes(PNG)
                    return SimpleNamespace(stdout="")
                raise AssertionError(command)

            with patch("news_agent.research_tools.require_public_url"):
                with patch("news_agent.research_tools.evidence_dir", return_value=root):
                    with patch("news_agent.research_tools.subprocess.run", side_effect=poppler):
                        snapshot = capture_pdf_response(response, response.url)
            html_path = root / f'{snapshot["id"]}.html'
            self.assertEqual(snapshot["method"], "pdf")
            self.assertEqual(snapshot["pdf_pages"], 2)
            self.assertEqual([item["page"] for item in snapshot["paragraphs"]], [1, 2])
            self.assertEqual(len(validate_pdf_capture(snapshot, html_path)), 2)

    def test_manifest_links_quote_to_pdf_page_and_render(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            snapshot, html_path = saved_pdf_capture(root)
            store = EpisodeStore(root / "runs")
            try:
                episode_id, revision_id = store.new_episode("bridge")
                source_id = store.add_source(episode_id, snapshot, html_path,
                                             hashlib.sha256(html_path.read_bytes()).hexdigest())
                store.add_claim(revision_id, "The bridge collapsed", [{
                    "source_id": source_id, "passage_id": "P1-1",
                    "quote": "The bridge collapsed on March 26, 2024.",
                    "stance": "supports", "origin": "agency.example"}], "fixture")
                manifest = store.manifest(revision_id)
                evidence = manifest["claims"][0]["evidence"][0]
                self.assertEqual(evidence["pdf_page"], 1)
                self.assertEqual(evidence["pdf_sha256"], snapshot["pdf_sha256"])
                self.assertEqual(evidence["pdf_page_image"], str(html_path.with_suffix(".png")))
                self.assertIn("PDF第1页", verification_markdown(manifest))
            finally:
                store.close()

    def test_replay_preserves_original_pdf_and_page_images(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            snapshots = root / "snapshots"
            snapshots.mkdir()
            snapshot, html_path = saved_pdf_capture(snapshots)
            other_url = "https://other.example/bridge"
            other_html = "<html><article>Other independent report.</article></html>"
            other_id = hashlib.sha256((other_url + other_html).encode()).hexdigest()[:16]
            (snapshots / f"{other_id}.html").write_text(other_html, encoding="utf-8")
            (snapshots / f"{other_id}.png").write_bytes(PNG)
            (snapshots / f"{other_id}.json").write_text(json.dumps(
                {"id": other_id, "url": other_url, "paragraphs": []}), encoding="utf-8")
            destination = root / "staged" / "evidence"
            stage_captures([snapshots], destination)
            self.assertEqual((destination / f'{snapshot["id"]}.pdf').read_bytes(),
                             html_path.with_suffix(".pdf").read_bytes())
            self.assertTrue((destination / snapshot["page_images"][1]).is_file())

    def test_changed_pdf_blocks_prepare_and_capture_review(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            snapshot, html_path = saved_pdf_capture(root)
            store = EpisodeStore(root / "runs")
            try:
                episode_id, _revision_id = store.new_episode("bridge")
                source_id = store.add_source(episode_id, snapshot, html_path,
                                             hashlib.sha256(html_path.read_bytes()).hexdigest())
                self.assertEqual(len(validate_pdf_capture(snapshot, html_path)), 2)
                html_path.with_suffix(".pdf").write_bytes(b"%PDF-1.4\nchanged")
                with self.assertRaisesRegex(ValueError, "Original PDF"):
                    prepare_episode("bridge", root, store)
                with self.assertRaisesRegex(ValueError, "Original PDF"):
                    store.review_capture(source_id, True, "reviewed")
            finally:
                store.close()

    def test_changed_page_image_or_text_blocks_replay(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            snapshot, html_path = saved_pdf_capture(root)
            second = root / snapshot["page_images"][1]
            second.write_bytes(PNG + b"changed")
            with self.assertRaisesRegex(ValueError, "screenshot changed"):
                validate_pdf_capture(snapshot, html_path)
            second.write_bytes(PNG)
            snapshot["paragraphs"][0]["text"] = "An invented claim."
            with self.assertRaisesRegex(ValueError, "paragraphs differ"):
                validate_pdf_capture(snapshot, html_path)
            snapshot["paragraphs"][0]["text"] = "The bridge collapsed on March 26, 2024."
            snapshot["paragraphs"][0]["id"] = "P1-forged"
            with self.assertRaisesRegex(ValueError, "paragraphs differ"):
                validate_pdf_capture(snapshot, html_path)


if __name__ == "__main__":
    unittest.main()
