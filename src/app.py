import atexit
import os
import signal
import threading
from pathlib import Path

import webview

from engine import Engine
from markdown_doc import parse_markdown
from settings import LANGUAGES, SPEAKERS, STYLES, load_preferences, model_path, save_preferences


class Bridge:
    def __init__(self, engine):
        self._engine = engine
        self._window = None
        self._preference_lock = threading.Lock()

    def initialize(self):
        return dict(speakers=SPEAKERS, languages=LANGUAGES, styles=STYLES, preferences=load_preferences())

    def status(self):
        return self._engine.status()

    def parse(self, text):
        if not isinstance(text, str) or len(text) > 5_000_000:
            raise ValueError('Markdown files must be under 5 MB')
        return parse_markdown(text)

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

    def generate(self, job_id, text, voice):
        return self._engine.submit(job_id, text, voice['speaker'], voice['language'], voice['instruct'])

    def job(self, job_id):
        return self._engine.job(job_id)

    def cancel(self, ids):
        self._engine.cancel(ids)

    def export(self, keys, name):
        safe_name = Path(name).stem + '.wav'
        files = self._window.create_file_dialog(webview.FileDialog.SAVE, save_filename=safe_name,
                                               file_types=('WAV audio (*.wav)',))
        if not files:
            return False
        destination = Path(files[0] if isinstance(files, (tuple, list)) else files)
        self._engine.export(keys, destination)
        return True


def main(on_ready=None):
    engine = Engine(model_path())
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
