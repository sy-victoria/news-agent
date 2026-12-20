import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from news_agent.article_filter import clean_article_paragraphs
from news_agent.capture_cleanup import reprocess_saved_capture


class CaptureCleanupTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
