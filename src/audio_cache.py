"""Private, disposable audio directories guarded by an application/worker lease."""
import fcntl
import os
import re
import shutil
import time
from pathlib import Path

from performance import elapsed_ms, monotonic_ns

LEGACY_AUDIO = re.compile(r'[0-9a-f]{64}\.(?:wav|partial|wav\.partial)\Z')
SESSION_DIRECTORY = re.compile(r'session-[0-9a-f]{32}\Z')


class SessionLease:
    def __init__(self, runtime):
        self.fd = os.open(runtime / 'audio-session.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        deadline = time.monotonic() + 3
        try:
            while True:
                try:
                    fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise RuntimeError('Another QwenTTS Reader session is still running')
                    time.sleep(0.05)
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.fd is not None:
            # The worker inherits the open file description. Closing the parent
            # descriptor alone cannot release its lease while the worker lives.
            os.close(self.fd)
            self.fd = None


class AudioCache:
    def __init__(self, runtime, model, trace):
        self.root = runtime / 'audio'
        self.trace = trace
        self.session = self.root / f'session-{trace.session_id}'
        if (self.root.is_symlink() or model.resolve().is_relative_to(self.root.resolve())
                or self.root.resolve().is_relative_to(model.resolve())):
            raise RuntimeError('The temporary audio directory overlaps a protected path')
        self.root.mkdir(mode=0o700, exist_ok=True)
        started = monotonic_ns()
        count = 0
        for path in self.root.iterdir():
            if path.is_symlink():
                continue
            if path.is_file() and LEGACY_AUDIO.fullmatch(path.name):
                path.unlink()
                count += 1
            elif path.is_dir() and SESSION_DIRECTORY.fullmatch(path.name):
                shutil.rmtree(path)
                count += 1
        trace.emit('cache_cleanup', reason='startup', duration_ms=elapsed_ms(started), removed_entries=count)
        self.session.mkdir(mode=0o700)

    def document(self, document_id):
        path = self.session / f'document-{document_id}'
        path.mkdir(mode=0o700)
        return path

    def remove(self, path, reason, document_id=None):
        if path != self.session and path.parent != self.session:
            raise ValueError('Invalid temporary directory')
        started = monotonic_ns()
        count = 0
        if path.is_dir() and not path.is_symlink():
            count = sum(1 for child in path.rglob('*') if child.is_file())
            shutil.rmtree(path)
        self.trace.emit('cache_cleanup', reason=reason, document_id=document_id,
                        duration_ms=elapsed_ms(started), removed_entries=count)

    def protected(self, destination):
        return Path(destination).resolve().is_relative_to(self.root.resolve())
