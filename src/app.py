import atexit
import base64
import os
import json
import signal
import threading
import time

from pathlib import Path

APP_STARTED_NS = time.monotonic_ns()

import webview

from documents import Document, LIMIT
from engine import Engine
from markdown_doc import parse_markdown
from performance import elapsed_ms, monotonic_ns
from reference_conditioning import MODES, TRANSCRIPTS
from settings import RUNTIME, LANGUAGES, SPEAKERS, STYLES, load_preferences, model_path, save_preferences


class Bridge:
    def __init__(self, engine):
        self._engine = engine
        self._window = None
        self._preference_lock = threading.Lock()
        self._protected = (RUNTIME, engine.model, engine.base_model)
        self._document = Document(self._protected)
        self._pending = None
        self._menu = None
        self._finder_path = None
        self._recent_file = RUNTIME / 'recent.json'
        try:
            paths = json.loads(self._recent_file.read_text())
            self._recent = [Path(p) for p in paths if isinstance(p, str) and Path(p).is_absolute()][:10]
        except (OSError, ValueError, TypeError):
            self._recent = []

    def install_menu(self):
        from mac_menu import ReaderMenu, on_main
        from webview.platforms.cocoa import BrowserView
        from webview.dom import _dnd_state

        def install():
            self._menu = ReaderMenu.alloc().init()
            self._menu.install(BrowserView.instances[self._window.uid].webview, self._recent)
            _dnd_state['num_listeners'] += 1
            if self._finder_path:
                self._menu.invoke('finder')

        on_main(install)

    def _closing(self):
        if self._menu is None:
            return True
        self._menu.invoke('quit')
        return False

    def document_title(self, title, dirty):
        from mac_menu import on_main
        def update():
            native = self._menu.webview.window()
            if native:
                native.setTitle_(title)
                native.setDocumentEdited_(dirty)
        on_main(update)

    def finish_close(self):
        self._window.destroy()

    def confirm_changes(self, name):
        from mac_menu import ask_save, on_main
        return on_main(lambda: ask_save(name))

    def _update_recent(self, path=None):
        from mac_menu import on_main
        self._recent[:] = ([path] + [p for p in self._recent if p != path][:9]) if path else []
        try:
            temp = self._recent_file.with_suffix('.tmp')
            temp.write_text(json.dumps([str(p) for p in self._recent]))
            temp.replace(self._recent_file)
        except OSError:
            pass
        if self._menu:
            on_main(self._menu.refresh)

    def clear_recent(self):
        self._update_recent()

    def preview(self, text):
        if len(text.encode('utf-8')) > LIMIT:
            raise ValueError('Document exceeds the 5 MB limit.')
        return parse_markdown(text, preview=True)

    def save_markdown(self, text, save_as=False):
        destination = None
        if save_as or not self._document.path:
            path = self._document.path
            files = self._window.create_file_dialog(webview.FileDialog.SAVE,
                directory=str(path.parent) if path else '', save_filename=path.name if path else 'Untitled.md')
            if not files:
                return None
            destination = Path(files[0] if isinstance(files, (tuple, list)) else files)
            if not destination.suffix:
                destination = destination.with_suffix('.md')
                if destination.exists():
                    raise ValueError('That Markdown file exists. Choose its full name to confirm replacement.')
        name = self._document.save(text, destination)
        self._update_recent(self._document.path)
        return name

    def commit_document(self):
        self._document = self._pending or Document(self._protected)
        self._pending = None
        if self._document.path:
            self._update_recent(self._document.path)

    def initialize(self):
        return dict(speakers=SPEAKERS, languages=LANGUAGES, styles=STYLES, preferences=load_preferences(), synthesis_modes=MODES, reference_languages=list(TRANSCRIPTS))

    def status(self):
        return self._engine.status()

    def parse(self, text, document_id):
        if type(document_id) is not int or document_id <= 0:
            raise ValueError('Invalid document ID')
        if not isinstance(text, str) or len(text.encode('utf-8')) > LIMIT:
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

    def open_markdown(self, action='open', dropped=None):
        self._pending = None
        if action in ('new', 'close'):
            return dict(name='Untitled.md', text='')
        if action == 'finder':
            path = self._finder_path
            self._finder_path = None
            if not path:
                return None
        elif action == 'revert':
            path = self._document.path
            if not path:
                return None
        elif action.startswith('recent:'):
            path = self._recent[int(action.split(':')[1])]
        elif action == 'drop':
            from webview.dom import _dnd_state
            matches = [path for name, path in _dnd_state['paths'] if name == dropped]
            _dnd_state['paths'].clear()
            if not matches:
                raise ValueError('Use File → Open to select this document.')
            path = matches[-1]
        else:
            files = self._window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=False,
                file_types=('Markdown (*.md;*.markdown;*.txt;*.mdown;*.mkd)',))
            if not files:
                return None
            path = files[0]
        candidate = Document(self._protected)
        result = candidate.read(path)
        self._pending = candidate
        return result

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
    from webview.platforms.cocoa import BrowserView

    class ReaderAppDelegate(BrowserView.AppDelegate):
        def application_openFile_(self, application, filename):
            bridge._finder_path = Path(filename)
            if bridge._menu:
                bridge._menu.invoke('finder')
            return True

    BrowserView.AppDelegate = ReaderAppDelegate
    ui = Path(__file__).with_name('ui')
    html = (ui / 'index.html').read_text().replace('/* LOCAL_CSS */', (ui / 'style.css').read_text()).replace('/* LOCAL_JS */', (ui / 'app.js').read_text())
    scripts = ['vendor/codemirror.js', 'editor.js']
    html = html.replace('/* EDITOR */', '\n'.join((ui / path).read_text() for path in scripts))
    window = webview.create_window('QwenTTS Reader', html=html, js_api=bridge, width=1100, height=780,
                                   min_size=(720, 540), background_color='#000000', text_select=True)
    bridge._window = window
    window.events.closing += bridge._closing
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
