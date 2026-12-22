import atexit
import base64
import os
import signal
import threading
import time

from pathlib import Path

APP_STARTED_NS = time.monotonic_ns()

import webview

from engine import Engine
from markdown_doc import parse_markdown
from performance import elapsed_ms, monotonic_ns
from reference_conditioning import MODES, TRANSCRIPTS
from settings import LANGUAGES, SPEAKERS, STYLES, load_preferences, model_path, save_preferences


class Bridge:
    def __init__(self, engine):
        self._engine = engine
        self._window = None
        self._preference_lock = threading.Lock()

    def initialize(self):
        return dict(speakers=SPEAKERS, languages=LANGUAGES, styles=STYLES, preferences=load_preferences(), synthesis_modes=MODES, reference_languages=list(TRANSCRIPTS))

    def status(self):
        return self._engine.status()

    def parse(self, text, document_id):
        if type(document_id) is not int or document_id <= 0:
            raise ValueError('Invalid document ID')
        if not isinstance(text, str) or len(text) > 5_000_000:
            raise ValueError('Markdown files must be under 5 MB')
        started = monotonic_ns()
        parsed = parse_markdown(text)
        self._engine.trace.emit('markdown_parsed', document_id=document_id, duration_ms=elapsed_ms(started),
                                paragraphs=len(parsed['paragraphs']),
                                chunks=len(parsed['sections']), independent_chunks=len(parsed['chunks']),
                                baseline_chunks=sum(len(item['chunks']) for item in parsed['paragraphs']))
        if not self._engine.new_document(document_id):
            return {'cancelled': True}
        return parsed

    def open_markdown(self):
        files = self._window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=False,
                                               file_types=('Markdown (*.md;*.markdown;*.txt)', 'All files (*.*)'))
        if not files:
            return None
        path = Path(files[0])
        if path.stat().st_size > 5_000_000:
            raise ValueError('Markdown files must be under 5 MB')
        return {'name': path.name, 'text': path.read_text(encoding='utf-8-sig')}

    def preferences(self, values):
        with self._preference_lock:
            save_preferences(values)

    def generate(self, job_id, text, voice, context):
        return self._engine.submit(job_id, text, voice['speaker'], voice['language'], voice['instruct'],
                                   document_id=context['document_id'], chunk_index=context['chunk_index'],
                                   paragraph_index=context['paragraph_index'], run_id=context['run_id'], purpose=context['purpose'],
                                   synthesis_mode=voice.get('synthesis_mode', 'custom'), reference_id=voice.get('reference_id'))

    def references(self, voice):
        return self._engine.references.list(voice)

    def generate_reference(self, job_id, voice):
        return self._engine.generate_reference(job_id, voice)

    def save_reference(self, job_id):
        return self._engine.save_reference(job_id)

    def preview_reference(self, reference_id, voice):
        reference = self._engine.references.get(reference_id, voice)
        return base64.b64encode(Path(reference['audio']).read_bytes()).decode('ascii')

    def approve_reference(self, reference_id, voice):
        self._engine.references.approve(reference_id, voice)

    def trace(self, event, fields):
        self._engine.trace.frontend(event, fields)

    def job(self, job_id):
        return self._engine.job(job_id)

    def stream_info(self, job_id):
        return self._engine.stream_info(job_id)

    def select_stream(self, job_id, speed, wanted):
        return self._engine.select_stream(job_id, speed, wanted)

    def stream_control(self, job_id, action, value=None):
        return self._engine.stream_control(job_id, action, value)

    def cancel(self, ids, reason='stop'):
        permitted = {'stop', 'document', 'navigation', 'settings', 'error', 'pause', 'ended'}
        self._engine.cancel(ids, reason if reason in permitted else 'stop')

    def export(self, keys, name, document_id):
        safe_name = Path(name).stem + '.wav'
        files = self._window.create_file_dialog(webview.FileDialog.SAVE, save_filename=safe_name,
                                               file_types=('WAV audio (*.wav)',))
        if not files:
            return False
        destination = Path(files[0] if isinstance(files, (tuple, list)) else files)
        self._engine.export(keys, destination, document_id)
        return True


def main(on_ready=None):
    engine = Engine(model_path(), started_ns=APP_STARTED_NS)
    atexit.register(engine.close)
    bridge = Bridge(engine)
    ui = Path(__file__).with_name('ui')
    html = (ui / 'index.html').read_text().replace('/* LOCAL_CSS */', (ui / 'style.css').read_text()).replace('/* LOCAL_JS */', (ui / 'app.js').read_text())
    window = webview.create_window('QwenTTS Reader', html=html, js_api=bridge, width=1100, height=780,
                                   min_size=(720, 540), background_color='#000000', text_select=True)
    bridge._window = window
    window.events.closing += engine.close
    window.events.closed += engine.close

    def terminate(*_):
        engine.close()
        os._exit(0)

    signal.signal(signal.SIGTERM, terminate)
    signal.signal(signal.SIGINT, terminate)
    try:
        webview.start(func=on_ready, args=(window, engine) if on_ready else None, gui='cocoa', http_server=False, debug=False, private_mode=True)
    finally:
        engine.close()


if __name__ == '__main__':
    main()
