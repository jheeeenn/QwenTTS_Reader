import base64
import tempfile
import unittest
from pathlib import Path

from engine import Engine
from markdown_doc import parse_markdown
from section_plan import MAX_SECTION_UNITS
from stream_playback import StreamPlayback

RATE = 24000


def new_job():
    return {'request': {'id': '1'}, 'state': 'generating', 'pcm': bytearray(), 'rate': RATE}


class FakeOutput:
    """A deterministic output timeline for transport and packet continuity tests."""
    def __init__(self, rate):
        self.rate = rate
        self.reset()
        self.rate_multiplier = 1.0

    def reset(self):
        self.position = self.played = self.scheduled = 0
        self.running = False
        self.buffers = []

    def append(self, pcm):
        self.buffers.append(pcm)
        self.scheduled += len(pcm) // 2

    def start(self):
        self.running = True

    def pause(self):
        self.running = False

    def speed(self, value):
        self.rate_multiplier = value

    def snapshot(self):
        return self.position, self.played, self.scheduled

    def advance(self, frames, confirm=True):
        if self.running:
            self.position = min(self.scheduled, self.position + frames)
            if confirm and self.position == self.scheduled:
                self.played = self.scheduled

    def close(self):
        self.reset()


class SectionTests(unittest.TestCase):
    def test_fixture_sections_cover_every_lexical_character(self):
        for language in ('english', 'chinese'):
            document = parse_markdown((Path(__file__).parent/'fixtures'/f'section-{language}.md').read_text())
            self.assertGreater(len(document['chunks']), 4)
            self.assertEqual(len(document['sections']), 1)
            section = document['sections'][0]
            self.assertLessEqual(section['units'], MAX_SECTION_UNITS)
            normalize = lambda s: ''.join(c.lower() for c in s if c.isalnum())
            self.assertEqual(normalize(section['text']), normalize(''.join(p['text'] for p in document['paragraphs'])))
            self.assertEqual(set(section['anchors']), set(range(4)))
            self.assertTrue(section['anchors'][2]['text'].startswith(document['paragraphs'][2]['text']))

    def test_major_boundaries_and_bounded_long_paragraph(self):
        doc = parse_markdown('# Title\n\nOpening.\n\n### Subheading\n\nMore detail.\n\n## New section\n\n' + 'A sentence in the next section. ' * 80)
        self.assertEqual(doc['sections'][0]['paragraph'], 0)
        self.assertEqual(doc['sections'][0]['end_paragraph'], 3)
        self.assertEqual(doc['sections'][1]['paragraph'], 4)
        self.assertTrue(all(s['units'] <= MAX_SECTION_UNITS for s in doc['sections']))
        source = ''.join(c.lower() for p in doc['paragraphs'] for c in p['text'] if c.isalnum())
        planned = ''.join(c.lower() for s in doc['sections'] for c in s['text'] if c.isalnum())
        self.assertEqual(source, planned)


class StreamingPlaybackTests(unittest.TestCase):
    def test_first_packet_starts_before_section_complete_and_appends_contiguously(self):
        player = StreamPlayback(FakeOutput)
        job = new_job()
        self.assertEqual(player.select(job, 1)['state'], 'buffering')
        packet = b'\x01\x00' * RATE
        job['pcm'].extend(packet)
        self.assertEqual(player.update()['state'], 'starting')
        player.output.advance(RATE // 2)
        self.assertEqual(player.update()['state'], 'playing')
        self.assertFalse(player.status()['complete'])
        job['pcm'].extend(b'\x02\x00' * RATE)
        player.update()
        self.assertEqual(b''.join(player.output.buffers), job['pcm'])
        job['state'] = 'done'
        player.output.advance(2 * RATE)
        self.assertEqual(player.update()['state'], 'ended')
        self.assertEqual(player.status()['position_ms'], 2000)

    def test_pause_seek_resume_and_underrun_rebase(self):
        player = StreamPlayback(FakeOutput)
        job = new_job()
        job['pcm'].extend(b'\0\0' * RATE)
        player.select(job, 1)
        player.output.advance(RATE//2)
        self.assertEqual(player.set_wanted(False)['position_ms'], 500)
        player.output.advance(RATE)
        self.assertEqual(player.update()['position_ms'], 500)
        player.seek(250)
        player.set_speed(1.5)
        job['pcm'].extend(b'\0\0' * RATE)
        player.set_wanted(True)
        player.output.advance(2 * RATE)
        status = player.update()
        self.assertEqual(status['position_ms'], 2000)
        self.assertEqual(status['state'], 'buffering')
        self.assertEqual(status['underruns'], 1)
        job['pcm'].extend(b'\x03\x00' * RATE)
        job['state'] = 'done'
        self.assertEqual(player.update()['state'], 'starting')
        self.assertEqual(b''.join(player.output.buffers), b'\x03\x00' * RATE)
        player.output.advance(RATE)
        self.assertEqual(player.update()['state'], 'ended')
        self.assertEqual(player.status()['position_ms'], 3000)

    def test_packet_delivery_is_ordered_and_cancelled_packets_ignored(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            engine = Engine(root/'missing',root)
            try:
                job = new_job()
                job['context'] = {'job_id': '1'}
                engine.active = '1'
                engine.active_job = engine.jobs['1'] = job
                packet = b'\x04\x00' * 10
                message = {'id':'1','rate':RATE,'offset':0,'frames':10,'pcm':base64.b64encode(packet).decode(),'sent_ns':0}
                engine._packet(message)
                self.assertEqual(job['pcm'], packet)
                with self.assertRaises(ValueError):
                    engine._packet(message)
                engine.jobs.pop('1')
                engine._packet(message)
                self.assertEqual(job['pcm'], packet)
            finally:
                engine.active = engine.active_job = None
                engine.close()


if __name__ == '__main__':
    unittest.main()
