import tempfile
import unittest
import wave
from pathlib import Path

from engine import Engine
from markdown_doc import MAX_CHUNK, chunk_text, parse_markdown
from settings import validate_preferences


class ReaderTests(unittest.TestCase):
    def test_markdown_preview_and_speech(self):
        parsed = parse_markdown('# Heading\n\n**Bold** [label](https://example.org) ![cat](https://example.org/a.png)\n\n- Item\n- Next\n\n<script>bad()</script>\n\n```py\nprint(1)\n```')
        self.assertEqual(parsed['paragraphs'][1]['text'], 'Bold label cat')
        self.assertIn('<strong>Bold</strong>', parsed['html'])
        self.assertIn('<p data-paragraph="2">Item</p>', parsed['html'])
        self.assertNotIn('https://example.org', parsed['html'])
        self.assertNotIn('<script>', parsed['html'])
        self.assertNotIn('print(1)', [p['text'] for p in parsed['paragraphs']])

    def test_chunks(self):
        text = 'This is a sentence. ' * 100
        chunks = chunk_text(text)
        self.assertEqual(' '.join(chunks), text.strip())
        self.assertTrue(all(len(chunk) <= MAX_CHUNK + 1 for chunk in chunks))
        self.assertEqual(''.join(chunk_text('中' * 1000)), '中' * 1000)

    def test_preferences_and_missing_model(self):
        self.assertEqual(validate_preferences({'speed': 42, 'speaker': 'bad'})['speed'], 2)
        with tempfile.TemporaryDirectory() as path:
            engine = Engine(Path(path) / 'missing', Path(path))
            self.assertEqual(engine.status()['state'], 'error')
            engine.close()

    def test_export(self):
        with tempfile.TemporaryDirectory() as path:
            engine = Engine(Path(path) / 'missing', Path(path))
            key = 'a' * 64
            with wave.open(str(engine.cache / (key + '.wav')), 'wb') as audio:
                audio.setparams((1, 2, 24000, 0, 'NONE', 'not compressed'))
                audio.writeframes(b'\x00\x00' * 100)
            out = Path(path) / 'output.wav'
            engine.export([key, key], out)
            with wave.open(str(out), 'rb') as audio:
                self.assertEqual(audio.getnframes(), 200)
            engine.close()


if __name__ == '__main__':
    unittest.main()
