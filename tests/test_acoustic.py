import unittest
from pathlib import Path
from unittest.mock import Mock

from chunk_plan import MAX_CHUNK, MAX_UNITS, speech_units
from generation_profile import SAMPLING, SEED, generate_audio
from markdown_doc import parse_markdown


class AcousticTests(unittest.TestCase):
    def test_bilingual_chunk_grouping_and_navigation(self):
        for lang in ('english', 'chinese'):
            with self.subTest(language=lang):
                source = (Path(__file__).parent / 'fixtures' / f'acoustic-{lang}.md').read_text()
                doc = parse_markdown(source)
                self.assertEqual(len(doc['paragraphs']), 4)
                self.assertEqual(len(doc['chunks']), 2)
                self.assertEqual([(c['paragraph'], c['end_paragraph']) for c in doc['chunks']], [(0, 1), (2, 3)])
                first = doc['chunks'][0]
                self.assertTrue(first['text'].startswith(doc['paragraphs'][0]['text']))
                self.assertEqual(first['anchors'][1]['text'], doc['paragraphs'][1]['text'])
                if lang == 'chinese':
                    self.assertNotIn('。 ', first['text'])

    def test_long_document_chunks_bounded_and_paragraphs_covered(self):
        source = '# Topic\n\n' + 'The reader should preserve the text of every sentence. ' * 30 + '\n\n' + '中文句子连续朗读，保留语义和所有内容。' * 40
        doc = parse_markdown(source)
        chunks = doc['chunks']
        self.assertGreater(len(chunks), 5)
        self.assertEqual(chunks[0]['paragraph'], 0)
        self.assertEqual(chunks[0]['end_paragraph'], 1)
        self.assertTrue(all(len(chunk['text']) <= MAX_CHUNK and speech_units(chunk['text']) <= MAX_UNITS for chunk in chunks))
        self.assertEqual(set(p for chunk in chunks for p in chunk['anchors']), {0, 1, 2})

    def test_generation_passes_only_supported_parameters_and_resets_rng(self):
        model, mx = Mock(), Mock()
        generate_audio(model, mx, 'Hello', 'ryan', 'English', 'Speak clearly.')
        generate_audio(model, mx, '你好', 'vivian', 'Chinese', 'Speak clearly.')
        self.assertEqual(mx.random.seed.call_count, 2)
        mx.random.seed.assert_called_with(SEED)
        model.generate_custom_voice.assert_any_call(text='Hello', speaker='ryan', language='english',
                                                     instruct='Speak clearly.', verbose=False, stream=True,
                                                     streaming_interval=1.0, **SAMPLING)
        model.generate_custom_voice.assert_called_with(text='你好', speaker='vivian', language='chinese',
                                                       instruct='Speak clearly.', verbose=False, stream=True,
                                                       streaming_interval=1.0, **SAMPLING)


if __name__ == '__main__':
    unittest.main()
