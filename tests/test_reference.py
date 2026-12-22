import tempfile
import unittest
import wave
from pathlib import Path

from reference_conditioning import ReferenceStore, TRANSCRIPTS
from settings import STYLES, load_preferences, validate_preferences
from unittest.mock import patch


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

    def test_fresh_default_and_saved_synthesis_modes(self):
        self.assertEqual(validate_preferences({})['synthesis_mode'], 'icl')
        self.assertEqual(validate_preferences({})['language'], 'English')
        for mode in ('custom', 'embedding', 'icl'):
            self.assertEqual(validate_preferences({'synthesis_mode': mode})['synthesis_mode'], mode)
        with tempfile.TemporaryDirectory() as directory, patch('settings.RUNTIME', Path(directory)):
            self.assertEqual(load_preferences()['synthesis_mode'], 'icl')
            path = Path(directory) / 'preferences.json'
            path.write_text('{"speaker":"vivian","language":"Chinese","speed":1.25}')
            self.assertEqual(load_preferences()['synthesis_mode'], 'custom')
            path.write_text('{"speaker":"vivian","language":"Chinese","speed":1.25,"synthesis_mode":"embedding"}')
            saved = load_preferences()
            self.assertEqual((saved['speaker'], saved['language'], saved['speed'], saved['synthesis_mode']),
                             ('vivian', 'Chinese', 1.25, 'embedding'))
