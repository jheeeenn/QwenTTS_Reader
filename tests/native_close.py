"""macOS integration check. Run with the Reader closed and src + .runtime/vendor on PYTHONPATH."""
import os
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path


def exercise(action):
    from app import main
    from mac_menu import A, on_main
    from webview.platforms.cocoa import BrowserView

    failures = []

    def drive(window, engine):
        def wait(expression):
            for _ in range(200):
                if window.evaluate_js(expression):
                    return
                time.sleep(.05)
            raise AssertionError(expression)

        try:
            window.events.loaded.wait(10)
            wait("typeof editor !== 'undefined' && !!editor && !!$('play').onclick")
            with tempfile.TemporaryDirectory() as folder:
                destination = Path(folder) / 'Saved.md'
                window._js_api._recent_file = Path(folder) / 'recent.json'
                window.create_file_dialog = lambda *args, **kwargs: [str(destination)]
                window.run_js("void documentCommand('new')")
                wait("hasDocument && !busy")
                window.run_js("editor.dispatch({changes:{from:0,insert:'Hello 世界'}}); void documentCommand('save')")
                wait("savedText === 'Hello 世界' && !busy")
                assert destination.read_text() == 'Hello 世界'
                if action == 'quit':
                    on_main(lambda: A.NSApp.terminate_(None))
                else:
                    on_main(lambda: BrowserView.instances[window.uid].window.performClose_(None))
                assert window.events.closed.wait(5)
                assert destination.read_text() == 'Hello 世界'
        except Exception:
            failures.append(traceback.format_exc())
            window.destroy()

    main(drive)
    if failures:
        raise AssertionError(failures[0])


if __name__ == '__main__':
    action = os.environ.get('READER_CLOSE_TEST')
    if action:
        exercise(action)
    else:
        # Window disappearance alone misses a bridge thread stuck at Python shutdown.
        for method in ('red', 'quit'):
            subprocess.run([sys.executable, '-u', os.path.relpath(__file__)], check=True, timeout=30,
                           env=dict(os.environ, READER_CLOSE_TEST=method))
            print(f'{method}: saved, closed and process exited')
