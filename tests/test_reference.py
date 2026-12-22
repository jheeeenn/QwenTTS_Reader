import tempfile
import unittest
import wave
from pathlib import Path

from reference_conditioning import ReferenceStore, TRANSCRIPTS
from settings import STYLES, validate_preferences


class ReferenceTests(unittest.TestCase):
    def test_immutable_candidates_and_approval_scoped_to_voice(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory)
            voice = dict(speaker='vivian', language='English', instruct=STYLES['calm'])
            source = runtime / 'source.wav'
            with wave.open(str(source), 'wb') as wav:
                wav.setparams((1, 2, 24000, 0, 'NONE', 'not compressed'))
                wav.writeframes(b'\x00\x00' * 24000)
            store = ReferenceStore(runtime)
            first = store.save(source, voice, TRANSCRIPTS['English'])
            second = store.save(source, voice, TRANSCRIPTS['English'])
            self.assertNotEqual(first['id'], second['id'])
            self.assertFalse(first['approved'])
            store.approve(first['id'], voice)
            self.assertTrue(store.get(first['id'], voice)['approved'])
            self.assertFalse(store.get(second['id'], voice)['approved'])
            source.unlink()
            self.assertTrue(Path(first['audio']).exists())
            with self.assertRaises(ValueError):
                store.get(first['id'], dict(voice, language='Chinese'))
            self.assertEqual(store.list(dict(voice, instruct='different')), [])
            with self.assertRaises(ValueError):
                store.get('../preferences')

    def test_legacy_preferences_default_to_custom_voice(self):
        self.assertEqual(validate_preferences({})['synthesis_mode'], 'custom')
        self.assertEqual(validate_preferences({'synthesis_mode': 'icl'})['synthesis_mode'], 'icl')
        self.assertEqual(validate_preferences({'synthesis_mode': 'arbitrary'})['synthesis_mode'], 'custom')
