import codecs
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from documents import Document
from markdown_doc import parse_markdown


class DocumentTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.file = self.folder / 'notes.md'
        self.document = Document()

    def test_bilingual_roundtrip_and_save_as(self):
        original = codecs.BOM_UTF8 + '# 中文\r\nHello'.encode()
        self.file.write_bytes(original)
        opened = self.document.read(self.file)
        self.assertEqual(opened['text'], '# 中文\nHello')
        copy = self.folder / 'copy.md'
        self.document.save(opened['text'], copy)
        self.document.save('new\ntext')
        self.assertEqual(copy.read_bytes(), codecs.BOM_UTF8 + b'new\r\ntext')
        self.assertEqual(self.file.read_bytes(), original)

    def test_external_changes_and_failed_write(self):
        self.document.save('original', self.file)
        self.file.write_text('other edits')
        with self.assertRaises(ValueError):
            self.document.save('overwrite')
        self.document.read(self.file)
        with patch('documents.os.fsync', side_effect=OSError):
            with self.assertRaises(OSError):
                self.document.save('incomplete')
        self.assertEqual(self.file.read_text(), 'other edits')
        self.assertEqual(list(self.folder.iterdir()), [self.file])

    def test_preview_matches_reader_without_building_speech(self):
        source = '# 中文\n\n**English** and [links](https://example.com)\n\n- One\n- Two'
        full = parse_markdown(source)
        with patch('markdown_doc.build_sections', side_effect=AssertionError):
            preview = parse_markdown(source, preview=True)
        self.assertEqual(preview, dict(html=full['html'], count=len(full['paragraphs'])))

    def test_protected_folders_and_extensions(self):
        with self.assertRaises(ValueError):
            Document([self.folder]).save('text', self.file)
        with self.assertRaises(ValueError):
            self.document.save('text', self.folder / 'reference.wav')
