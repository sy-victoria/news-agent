import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from news_agent.article_filter import clean_article_paragraphs
from news_agent.capture_cleanup import reprocess_saved_capture


class CaptureCleanupTests(unittest.TestCase):
    def test_visible_published_box_after_article_can_correct_date(self):
        from news_agent.capture_cleanup import visible_publication_evidence

        html = ("<h1>Annual report</h1><article>" + "Report body. " * 100 +
                "</article><aside><div><h3>Published</h3><div>January 10, 2025</div></div></aside>")
        self.assertEqual(visible_publication_evidence(html, "2025-01-10"), "January 10, 2025")
        with self.assertRaisesRegex(ValueError, "not visible"):
            visible_publication_evidence(html, "2025-01-11")

    def test_preserves_crlf_when_validating_capture_identity(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            source.mkdir()
            url = "https://agency.example/report"
            body = "Observed annual temperatures were reported. " * 8
            html = f"<h1>Annual report</h1>\r\n<div>January 10, 2025</div><article>{body}</article>"
            source_id = hashlib.sha256((url + html).encode("utf-8")).hexdigest()[:16]
            (source / f"{source_id}.html").write_bytes(html.encode("utf-8"))
            image = Image.new("RGB", (100, 60), "white")
            ImageDraw.Draw(image).text((4, 4), "Report", fill="black")
            image.save(source / f"{source_id}.png")
            original = source / f"{source_id}.json"
            original.write_text(json.dumps({"id": source_id, "url": url, "method": "http",
                "published": "2025-01-09", "paragraphs": [{"id": "P1", "text": body}]}),
                encoding="utf-8")
            result = reprocess_saved_capture(original, root / "corrected", published="2025-01-10")
            self.assertEqual(result["visible_publication_evidence"], "January 10, 2025")
            self.assertEqual((root / "corrected" / f"{source_id}.html").read_bytes(),
                             html.encode("utf-8"))

    def test_removes_only_exact_ui_lines(self):
        paragraphs = [
            {"id": "P1", "text": "- Bookmark"},
            {"id": "P2", "text": "- CommentsGo to comments"},
            {"id": "P3", "text": "Join our commenting forum"},
            {"id": "P4", "text": "The player comments on the result."},
            {"id": "P5", "text": "ACCESS TO DATA (five year) | ACCESS TO DATA (annual) | DOWNLOAD IMAGE"},
            {"id": "P6", "text": "ACCESS TO DATA | DOWNLOAD IMAGE"},
            {"id": "P7", "text": "Share"},
            {"id": "P8", "text": "The report shares its source data."},
        ]
        kept, removed = clean_article_paragraphs(paragraphs)
        self.assertEqual(removed, ["P1", "P2", "P3", "P5", "P6", "P7"])
        self.assertEqual(kept, [paragraphs[3], paragraphs[7]])

    def test_reprocesses_saved_capture_without_changing_original(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            source.mkdir()
            url = "https://newspaper.example/story"
            html = "<article>" + "The final score was 6-3, 6-2. " * 10 + "</article>"
            source_id = hashlib.sha256((url + html).encode("utf-8")).hexdigest()[:16]
            html_path = source / f"{source_id}.html"
            html_path.write_text(html, encoding="utf-8")
            image = Image.new("RGB", (100, 60), "white")
            ImageDraw.Draw(image).text((4, 4), "Article", fill="black")
            image.save(source / f"{source_id}.png")
            snapshot = {"id": source_id, "url": url, "method": "http",
                        "paragraphs": [
                            {"id": "P1", "text": "The final score was 6-3, 6-2. " * 6},
                            {"id": "P2", "text": "- Bookmark"},
                            {"id": "P3", "text": "The winning player was interviewed after the match. " * 4},
                            {"id": "P4", "text": "- CommentsGo to comments"}]}
            old_json = source / f"{source_id}.json"
            old_json.write_text(json.dumps(snapshot), encoding="utf-8")
            old_hash = hashlib.sha256(old_json.read_bytes()).hexdigest()
            output = root / "cleaned"
            result = reprocess_saved_capture(old_json, output)
            self.assertEqual(result["removed_ui_passage_ids"], ["P2", "P4"])
            self.assertEqual(hashlib.sha256(old_json.read_bytes()).hexdigest(), old_hash)
            revised = json.loads((output / old_json.name).read_text(encoding="utf-8"))
            self.assertEqual([item["id"] for item in revised["paragraphs"]], ["P1", "P3"])
            self.assertEqual(revised["derived_from_json_sha256"], old_hash)
            with self.assertRaises(FileExistsError):
                reprocess_saved_capture(old_json, output)

    def test_corrects_only_a_date_visible_beside_the_heading(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            source.mkdir()
            url = "https://agency.example/report"
            body = "The annual report describes observed temperatures and sea ice. " * 5
            html = f"<h1>Annual report</h1><div>19 March 2024</div><article>{body}</article>"
            source_id = hashlib.sha256((url + html).encode("utf-8")).hexdigest()[:16]
            original = source / f"{source_id}.json"
            (source / f"{source_id}.html").write_text(html, encoding="utf-8")
            image = Image.new("RGB", (100, 60), "white")
            ImageDraw.Draw(image).text((4, 4), "Annual report", fill="black")
            image.save(source / f"{source_id}.png")
            original.write_text(json.dumps({"id": source_id, "url": url, "method": "http",
                "published": "2024-03-15", "paragraphs": [{"id": "P1", "text": body}]}),
                encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "not visible"):
                reprocess_saved_capture(original, root / "wrong", published="2024-03-20")
            result = reprocess_saved_capture(original, root / "corrected", published="2024-03-19")
            revised = json.loads(Path(result["snapshot"]).read_text(encoding="utf-8"))
            self.assertEqual(revised["published"], "2024-03-19")
            self.assertEqual(revised["original_published"], "2024-03-15")
            self.assertEqual(revised["visible_publication_evidence"], "19 March 2024")
            self.assertEqual(json.loads(original.read_text(encoding="utf-8"))["published"], "2024-03-15")


if __name__ == "__main__":
    unittest.main()
