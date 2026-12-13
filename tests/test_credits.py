"""Credits and licence report tests. No network, no dialog."""

from __future__ import annotations

import csv
import io
import tempfile
import unittest
from pathlib import Path

from fa.credits import (collect_credits, credits_csv, credits_markdown,
                        credits_text, write_credits)


def scene():
    return {
        "version": 1, "title": "Harbour | Nights", "duration": 4, "fps": 10,
        "layers": [
            {"id": "harbour", "name": "Harbour", "kind": "image",
             "path": "/tmp/harbour.png", "source": "loc",
             "source_url": "https://www.loc.gov/item/1/",
             "title": "Harbour at dusk", "author": "Ann Lee",
             "license": "Public domain", "attribution": "Ann Lee / LoC"},
            {"id": "harbour-copy", "name": "Harbour cutout", "kind": "image",
             "path": "/tmp/harbour.png", "source": "loc",
             "source_url": "https://www.loc.gov/item/1/",
             "title": "Harbour at dusk", "author": "Ann Lee",
             "license": "Public domain"},
            {"id": "met", "name": "Vase", "kind": "image", "path": "/tmp/vase.png",
             "source": "met", "title": "Vase, blue", "author": "Jo \"Painter\"",
             "license": "CC0", "source_url": ""},
            {"id": "text", "name": "Title", "kind": "text", "text": "Lights"},
        ],
    }


class CollectTests(unittest.TestCase):
    def test_one_record_per_page_url(self):
        records = collect_credits(scene())
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0]["title"], "Harbour at dusk")
        self.assertEqual(records[1]["source"], "met")

    def test_falls_back_to_title_and_author(self):
        project = {"title": "X", "layers": [
            {"id": "a", "name": "A", "kind": "image", "source": "nasa",
             "title": "Moon", "author": "NASA"},
            {"id": "b", "name": "B", "kind": "image", "source": "nasa",
             "title": "Moon", "author": "NASA"},
        ]}
        self.assertEqual(len(collect_credits(project)), 1)

    def test_layers_without_source_are_skipped(self):
        project = {"title": "X", "layers": [
            {"id": "plain", "name": "Plate", "kind": "image", "path": "/tmp/a.png"},
        ]}
        self.assertEqual(collect_credits(project), [])

    def test_empty_project(self):
        self.assertEqual(collect_credits({"layers": []}), [])
        markdown = credits_markdown({"title": "Empty", "layers": []})
        self.assertIn("No imported assets", markdown)
        self.assertTrue(markdown.startswith("# Credits — Empty"))


class FormatTests(unittest.TestCase):
    def test_markdown_escapes_pipes(self):
        text = credits_markdown(scene())
        self.assertIn("# Credits — Harbour | Nights", text)
        self.assertIn("| Harbour | Harbour at dusk | Ann Lee | Public domain | loc |", text)
        self.assertIn("https://www.loc.gov/item/1/", text)
        self.assertNotIn("Harbour cutout", text)

    def test_csv_quotes_commas_quotes_and_newlines(self):
        project = {"title": "CSV", "layers": [
            {"id": "a", "name": "A, one", "kind": "image", "source": "met",
             "title": "Line\nbreak", "author": 'Jo "Painter"',
             "license": "CC0", "source_url": "https://x/1"},
        ]}
        text = credits_csv(project)
        rows = list(csv.reader(io.StringIO(text)))
        self.assertEqual(rows[0][0], "Asset")
        self.assertEqual(rows[0][1], "Title")
        self.assertEqual(rows[1][0], "A, one")
        self.assertEqual(rows[1][1], "Line\nbreak")
        self.assertEqual(rows[1][2], 'Jo "Painter"')

    def test_text_dispatch_and_unknown_format(self):
        self.assertIn("| Asset |", credits_text(scene(), "markdown"))
        self.assertTrue(credits_text(scene(), "csv").startswith("Asset,Title"))
        with self.assertRaises(ValueError):
            credits_text(scene(), "pdf")


class WriterTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.directory = Path(work.name)

    def test_writes_markdown_and_csv_without_temp_files(self):
        markdown = write_credits(scene(), self.directory / "credits.md")
        text = markdown.read_text(encoding="utf-8")
        self.assertIn("Harbour at dusk", text)
        csv_path = write_credits(scene(), self.directory / "credits.csv")
        rows = list(csv.reader(io.StringIO(csv_path.read_text(encoding="utf-8"))))
        self.assertEqual(len(rows), 3)
        self.assertEqual(sorted(path.name for path in self.directory.iterdir()),
                         ["credits.csv", "credits.md"])

    def test_unknown_suffix_defaults_to_markdown(self):
        target = write_credits(scene(), self.directory / "credits.txt")
        self.assertTrue(target.read_text(encoding="utf-8").startswith("# Credits"))


if __name__ == "__main__":
    unittest.main()
