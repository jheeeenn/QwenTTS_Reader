"""Single-window Markdown file operations, independent of narration state."""
import codecs
import hashlib
import os
from pathlib import Path
import stat
import tempfile

LIMIT = 5_000_000
EXTENSIONS = {'.md', '.markdown', '.txt', '.mdown', '.mkd'}


def fingerprint(data):
    return hashlib.sha256(data).digest()


class Document:
    path = None
    original = None
    newline = '\n'
    bom = b''

    def __init__(self, protected=()):
        self.protected = tuple(path.resolve() for path in protected)

    def check_path(self, path):
        path = Path(path).resolve()
        if path.suffix.lower() not in EXTENSIONS:
            raise ValueError('Choose a Markdown or plain text file.')
        if any(path.is_relative_to(root) for root in self.protected):
            raise ValueError('Choose a file outside the runtime and model folders.')
        return path

    def read(self, path):
        path = self.check_path(path)
        if not path.is_file() or path.stat().st_size > LIMIT:
            raise ValueError('Choose an existing text file up to 5 MB.')
        data = path.read_bytes()
        text = data.decode('utf-8-sig')
        self.newline = '\r\n' if '\r\n' in text else '\r' if '\r' in text else '\n'
        self.bom = codecs.BOM_UTF8 if data.startswith(codecs.BOM_UTF8) else b''
        self.path, self.original = path, fingerprint(data)
        return dict(name=path.name, text=text.replace('\r\n', '\n').replace('\r', '\n'))

    def save(self, text, destination=None):
        path = self.check_path(destination or self.path)
        data = self.bom + text.replace('\n', self.newline).encode('utf-8')
        if len(data) > LIMIT:
            raise ValueError('Document exceeds the 5 MB limit. Shorten it before saving.')
        if path == self.path and (not path.is_file() or fingerprint(path.read_bytes()) != self.original):
            raise ValueError('The file changed on disk. Use Save As to keep your edits in a separate file.')
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.reader-', delete=False) as output:
            temp = Path(output.name)
            try:
                output.write(data)
                output.flush()
                os.fsync(output.fileno())
                if path.exists():
                    temp.chmod(stat.S_IMODE(path.stat().st_mode))
                temp.replace(path)
            finally:
                temp.unlink(missing_ok=True)
        self.path, self.original = path, fingerprint(data)
        return path.name
