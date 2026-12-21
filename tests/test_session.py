import json
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from audio_cache import AudioCache, SessionLease
from engine import Engine
from performance import PerformanceLog


class SessionTests(unittest.TestCase):
    def test_startup_recovers_only_owned_audio_and_close_removes_session(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory)
            model = runtime / 'model'
            model.mkdir()
            model_contents = model / 'weights.bin'
            model_contents.write_bytes(b'model')
            preferences = runtime / 'preferences.json'
            preferences.write_text('{}')
            export = runtime / 'export.wav'
            export.write_bytes(b'export')
            root = runtime / 'audio'
            root.mkdir()
            legacy = root / ('a' * 64 + '.wav')
            legacy.write_bytes(b'old')
            partial = root / ('b' * 64 + '.partial')
            partial.write_bytes(b'partial')
            stale = root / ('session-' + 'f' * 32)
            stale.mkdir()
            (stale / 'pending.partial').write_bytes(b'partial')
            unrelated = root / 'user-export.wav'
            unrelated.write_bytes(b'export')
            trace = PerformanceLog(runtime)
            storage = AudioCache(runtime, model, trace)
            self.assertFalse(legacy.exists())
            self.assertFalse(partial.exists())
            self.assertFalse(stale.exists())
            self.assertTrue(unrelated.exists())
            old = storage.document(1)
            (old / 'generated.wav').write_bytes(b'audio')
            storage.remove(old, 'document', 1)
            self.assertFalse(old.exists())
            storage.remove(storage.session, 'shutdown')
            self.assertFalse(storage.session.exists())
            for item in (model_contents, preferences, export, unrelated):
                self.assertTrue(item.exists())
            trace.finish()

    def test_session_lease_excludes_second_writer(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory)
            lease = SessionLease(runtime)
            try:
                with patch('audio_cache.time.sleep'):
                    with patch('audio_cache.time.monotonic', side_effect=[0, 4]):
                        with self.assertRaises(RuntimeError):
                            SessionLease(runtime)
            finally:
                lease.close()
            next_lease = SessionLease(runtime)
            next_lease.close()

    def test_export_remains_after_cleanup_and_temporary_destination_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory)
            engine = Engine(runtime / 'missing', runtime)
            key = 'c' * 64
            clip = engine.cache / f'{key}.wav'
            with wave.open(str(clip), 'wb') as wav:
                wav.setparams((1, 2, 24000, 0, 'NONE', 'not compressed'))
                wav.writeframes(b'\0\0' * 2400)
            output = runtime / 'preserved.wav'
            with self.assertRaises(ValueError):
                engine.export([key], engine.cache / 'export.wav')
            engine.export([key], output)
            engine.close()
            self.assertFalse(clip.exists())
            self.assertTrue(output.exists())
            events = [json.loads(line) for line in (runtime / 'performance.log').read_text().splitlines()]
            self.assertEqual(next(event for event in events if event['event'] == 'audio_export')['audio_ms'], 100)
            self.assertEqual(events[-1]['event'], 'session_summary')

    def test_rotation_and_trace_privacy(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory)
            with patch('performance.LOG_FILE_BYTES', 1200):
                trace = PerformanceLog(runtime)
                trace.frontend('playback_start', {'ttfa_ms': 25, 'job_id': '4', 'text': 'SECRET', 'filename': 'SECRET'})
                self.assertNotIn('SECRET', trace.path.read_text())
                for _ in range(80):
                    trace.emit('audio_transfer', transfer_ms=10)
                files = list(runtime.glob('performance.log*'))
                self.assertLessEqual(len(files), 5)
                self.assertLessEqual(sum(file.stat().st_size for file in files), 5 * 1200)
                for file in files:
                    for line in file.read_text().splitlines():
                        json.loads(line)
                trace.finish()
            self.assertEqual(json.loads(trace.path.read_text().splitlines()[-1])['event'], 'session_summary')


if __name__ == '__main__':
    unittest.main()
