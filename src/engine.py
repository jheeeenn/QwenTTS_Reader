import base64
import hashlib
import json
import os
import queue
import signal
import subprocess
import sys
import threading
import wave
from pathlib import Path

from settings import RUNTIME, SPEAKERS, LANGUAGES


class Engine:
    def __init__(self, model, runtime=RUNTIME):
        self.model = model
        self.cache = runtime / 'audio'
        self.cache.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.jobs = {}
        self.pending = queue.Queue()
        self.state = 'loading'
        self.error = ''
        self.active = None
        self.closed = False
        self.process = None
        self.fingerprint = ''
        if not model.is_dir():
            self.state, self.error = 'error', f'Model folder not found: {model}'
            return
        files = [(str(p.relative_to(model)), p.stat().st_size, p.stat().st_mtime_ns)
                 for p in sorted(model.rglob('*')) if p.is_file() and p.suffix in {'.json', '.safetensors', '.txt'}]
        self.fingerprint = hashlib.sha256(json.dumps([str(model), files, 'mlx-audio-0.6.12', 'pcm16-stream-v2']).encode()).hexdigest()
        env = dict(os.environ, HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1', HF_HUB_DISABLE_TELEMETRY='1',
                   HF_HOME=str(runtime / 'huggingface'), XDG_CACHE_HOME=str(runtime / 'cache'), PYTHONDONTWRITEBYTECODE='1')
        log = open(runtime / 'worker.log', 'a', encoding='utf-8')
        try:
            self.process = subprocess.Popen([sys.executable, '-u', str(Path(__file__).with_name('worker.py')), str(model)],
                                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
                                            text=True, bufsize=1, env=env, start_new_session=True)
        except OSError as error:
            self.state, self.error = 'error', str(error)
        finally:
            log.close()
        if self.process:
            threading.Thread(target=self._read, daemon=True).start()

    def status(self):
        with self.lock:
            return {'state': self.state, 'error': self.error, 'pid': self.process.pid if self.process else None}

    def _dispatch(self):
        if self.closed or self.active or self.state != 'ready':
            return
        while not self.pending.empty():
            job_id = self.pending.get_nowait()
            job = self.jobs.get(job_id)
            if not job or job['state'] != 'queued':
                continue
            if job['path'].is_file():
                job['state'] = 'done'
                continue
            try:
                self.process.stdin.write(json.dumps(job['request']) + '\n')
                self.process.stdin.flush()
                job['state'] = 'generating'
                self.active = job_id
                self.state = 'generating'
            except (OSError, ValueError) as error:
                job['state'], job['error'] = 'error', str(error)
                self.state, self.error = 'error', str(error)
            break

    def _read(self):
        try:
            for line in self.process.stdout:
                message = json.loads(line)
                with self.lock:
                    if self.closed:
                        break
                    kind = message['type']
                    if kind == 'fatal':
                        self.state, self.error = 'error', message['error']
                    elif kind == 'ready':
                        self.state = 'ready'
                    else:
                        job = self.jobs.get(message['id'])
                        if job and job['state'] != 'cancelled':
                            job['state'] = kind
                            job['error'] = message.get('error', '')
                        self.active = None
                        self.state = 'ready'
                    self._dispatch()
        except (OSError, ValueError) as error:
            with self.lock:
                self.error = str(error)
        finally:
            with self.lock:
                if not self.closed:
                    self.state = 'error'
                    self.error = self.error or 'Inference worker exited. Reopen the app to reload the model.'
                    for job in self.jobs.values():
                        if job['state'] in ('queued', 'generating'):
                            job['state'], job['error'] = 'error', self.error

    def submit(self, job_id, text, speaker, language, instruct):
        if not isinstance(text, str) or not text.strip() or len(text) > 300:
            raise ValueError('Invalid speech chunk')
        if speaker not in SPEAKERS or language not in LANGUAGES or not isinstance(instruct, str) or len(instruct) > 2000:
            raise ValueError('Invalid voice settings')
        key = hashlib.sha256(json.dumps([self.fingerprint, text, speaker, language, instruct], ensure_ascii=False).encode()).hexdigest()
        path = self.cache / f'{key}.wav'
        with self.lock:
            if self.closed or self.state == 'error':
                raise RuntimeError(self.error or 'Application is closing')
            if job_id in self.jobs:
                raise ValueError('Duplicate request')
            request = dict(id=job_id, text=text, speaker=speaker, language=language, instruct=instruct, destination=str(path))
            self.jobs[job_id] = dict(state='done' if path.is_file() else 'queued', path=path, request=request)
            if not path.is_file():
                self.pending.put(job_id)
                self._dispatch()
        return {'key': key}

    def job(self, job_id):
        with self.lock:
            job = self.jobs.get(job_id)
            if job is None:
                return {'state': 'cancelled'}
            state = job['state']
            result = {'state': state, 'error': job.get('error', '')}
            if state == 'done':
                result['audio'] = base64.b64encode(job['path'].read_bytes()).decode('ascii')
            if state in ('done', 'error', 'cancelled'):
                self.jobs.pop(job_id, None)
            return result

    def cancel(self, job_ids):
        with self.lock:
            for job_id in job_ids:
                self.jobs.pop(job_id, None)
                if self.active == job_id and not self.closed:
                    try:
                        self.process.stdin.write(json.dumps({'type': 'cancel', 'id': job_id}) + '\n')
                        self.process.stdin.flush()
                    except (OSError, ValueError):
                        pass

    def export(self, keys, destination):
        if not keys or any(len(key) != 64 or any(c not in '0123456789abcdef' for c in key) for key in keys):
            raise ValueError('Invalid audio export')
        destination = Path(destination)
        temp = destination.with_name(destination.name + '.partial')
        try:
            with wave.open(str(temp), 'wb') as output:
                params = None
                for key in keys:
                    with wave.open(str(self.cache / f'{key}.wav'), 'rb') as source:
                        current = (source.getnchannels(), source.getsampwidth(), source.getframerate())
                        if params is None:
                            params = current
                            output.setnchannels(params[0])
                            output.setsampwidth(params[1])
                            output.setframerate(params[2])
                        if params != current:
                            raise ValueError('Audio formats differ')
                        output.writeframes(source.readframes(source.getnframes()))
            temp.replace(destination)
        finally:
            temp.unlink(missing_ok=True)

    def close(self):
        with self.lock:
            if self.closed:
                return
            self.closed = True
            self.jobs.clear()
            self.state = 'closing'
            process = self.process
        if process is None:
            return
        try:
            if process.poll() is None:
                if self.active is None:
                    try:
                        process.stdin.write('{"type":"quit"}\n')
                        process.stdin.flush()
                    except (OSError, ValueError):
                        pass
                else:
                    os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=2)
        except ProcessLookupError:
            process.wait(timeout=2)
        finally:
            process.stdin.close()
            process.stdout.close()
            for partial in self.cache.glob('*.partial'):
                partial.unlink(missing_ok=True)
