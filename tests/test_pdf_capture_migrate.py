import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from news_agent.pdf_capture_migrate import migrate
from news_agent.research_tools import validate_pdf_capture
from tests.image_fixture import screenshot_png


class PdfCaptureMigrateTests(unittest.TestCase):
    def legacy_capture(self, root: Path) -> tuple[Path, str]:
        source = root / "legacy"
        source.mkdir()
        source_id = "0123456789abcdef"
        pdf = b"%PDF-1.4\noriginal archived bytes\n"
        digest = hashlib.sha256(pdf).hexdigest()
        (source / f"{source_id}.pdf").write_bytes(pdf)
        (source / f"{source_id}.png").write_bytes(screenshot_png())
        (source / f"{source_id}-page-002.png").write_bytes(screenshot_png())
        paragraphs = [{"id": "P1-1", "page": 1, "text": "Key Bridge collapsed."},
                      {"id": "P2-2", "page": 2, "text": "Six workers died."}]
        snapshot = {"id": source_id, "method": "pdf", "url": "https://example.org/brief.pdf",
                    "pdf_sha256": digest, "pdf_pages": 2,
                    "page_images": [f"{source_id}.png", f"{source_id}-page-002.png"],
                    "paragraphs": paragraphs}
        (source / f"{source_id}.json").write_text(json.dumps(snapshot), encoding="utf-8")
        (source / f"{source_id}.html").write_text(
            '<html><head><meta name="source-pdf-sha256" content="' + digest +
            '"></head><body><article data-derived-from="pdf">'
            '<p data-page="1">Key Bridge collapsed.</p>'
            '<p data-page="2">Six workers died.</p></article></body></html>', encoding="utf-8")
        return source, source_id

    def test_migration_keeps_original_and_validates_derived_pdf_pages(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source, source_id = self.legacy_capture(root)
            original = {p.name: p.read_bytes() for p in source.iterdir()}
            output = root / "derived"
            result = migrate(source, source_id, output)
            derived_id = result["id"]
            derived = json.loads((output / f"{derived_id}.json").read_text(encoding="utf-8"))
            validate_pdf_capture(derived, output / f"{derived_id}.html")
            self.assertEqual(result["pages"], 2)
            self.assertNotEqual(derived_id, source_id)
            self.assertEqual(derived_id, hashlib.sha256((
                derived["url"] + (output / f"{derived_id}.html").read_text(encoding="utf-8")
            ).encode("utf-8")).hexdigest()[:16])
            self.assertEqual(derived["legacy_json_sha256"], hashlib.sha256(
                original[f"{source_id}.json"]).hexdigest())
            self.assertEqual({p.name: p.read_bytes() for p in source.iterdir()}, original)

    def test_migration_rejects_legacy_text_mismatch_without_output(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source, source_id = self.legacy_capture(root)
            html = source / f"{source_id}.html"
            html.write_text(html.read_text(encoding="utf-8").replace(
                "Six workers died.", "Seven workers died."), encoding="utf-8")
            output = root / "derived"
            with self.assertRaisesRegex(ValueError, "paragraphs differ"):
                migrate(source, source_id, output)
            self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
