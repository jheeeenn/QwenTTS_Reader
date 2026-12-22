import base64
import hashlib
import json
import os
import queue
import secrets
import signal
import subprocess
import sys
import tempfile
import threading
import wave
from pathlib import Path

from audio_cache import AudioCache, SessionLease
from chunk_plan import speech_units
from section_plan import MAX_SECTION_UNITS
from stream_playback import StreamPlayback
from generation_profile import PROFILE_NAME, SAMPLING, SEED
from performance import PerformanceLog, elapsed_ms, monotonic_ns
from settings import RUNTIME, SPEAKERS, LANGUAGES, base_model_path
from reference_conditioning import MODES, ReferenceStore, TRANSCRIPTS


class Engine:
    def __init__(self, model, runtime=RUNTIME, started_ns=None):
        self.model = model.resolve()
        self.base_model = base_model_path()
        self.references = ReferenceStore(runtime)
        runtime.mkdir(parents=True, exist_ok=True)
        self.lease = SessionLease(runtime)
        try:
            audio_root = (runtime / 'audio').resolve()
            if self.base_model.is_relative_to(audio_root) or audio_root.is_relative_to(self.base_model):
                raise RuntimeError('The temporary audio directory overlaps the Base model')
            self.trace = PerformanceLog(runtime, started_ns)
            self.storage = AudioCache(runtime, self.model, self.trace)
            self.document_id = 0
            self.latest_document_id = 0
            self.cache = self.storage.document(self.document_id)
        except BaseException:
            self.lease.close()
            raise
        self.lock = threading.RLock()
        self.condition = threading.Condition(self.lock)
        self.switch_lock = threading.Lock()
        self.close_lock = threading.Lock()
        self.jobs = {}
        self.playback = StreamPlayback()
        self.pending = queue.Queue()
        self.state = 'loading'
        self.error = ''
        self.active = None
        self.active_job = None
        self.cancel_started = None
        self.switching = False
        self.closed = False
        self.process = None
        self.reader = None
        self.fingerprint = ''
        if not self.model.is_dir():
            self.state, self.error = 'error', f'Model folder not found: {self.model}'
            self.trace.emit('model_error', reason='missing_model')
            return
        files = [(str(p.relative_to(self.model)), p.stat().st_size, p.stat().st_mtime_ns)
                 for p in sorted(self.model.rglob('*')) if p.is_file() and p.suffix in {'.json', '.safetensors', '.txt'}]
        self.fingerprint = hashlib.sha256(json.dumps([str(self.model), files, 'mlx-audio-0.6.12', 'pcm16-section-stream-v3', PROFILE_NAME, SAMPLING, SEED]).encode()).hexdigest()
        env = dict(os.environ, HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1', HF_HUB_DISABLE_TELEMETRY='1',
                   HF_HOME=str(runtime / 'huggingface'), XDG_CACHE_HOME=str(runtime / 'cache'), PYTHONDONTWRITEBYTECODE='1')
        started = monotonic_ns()
        self.trace.emit('worker_launch')
        with open(runtime / 'worker.log', 'a', encoding='utf-8') as log:
            try:
                self.process = subprocess.Popen([sys.executable, '-u', str(Path(__file__).with_name('worker.py')), str(self.model), str(self.base_model)],
                                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
                                                text=True, bufsize=1, env=env, start_new_session=True,
                                                pass_fds=(self.lease.fd,))
            except OSError as error:
                self.state, self.error = 'error', str(error)
                self.trace.emit('worker_launch_error', reason=type(error).__name__)
        if self.process:
            self.trace.emit('worker_launched', pid=self.process.pid, duration_ms=elapsed_ms(started))
            self.reader = threading.Thread(target=self._read, daemon=True)
            self.reader.start()

    def status(self):
        with self.lock:
            return {'state': self.state, 'error': self.error, 'pid': self.process.pid if self.process else None}

    def _send(self, message):
        self.process.stdin.write(json.dumps(message) + '\n')
        self.process.stdin.flush()

    def _dispatch(self):
        if self.closed or self.switching or self.active or self.state != 'ready':
            return
        while not self.pending.empty():
            job_id = self.pending.get_nowait()
            job = self.jobs.get(job_id)
            if not job or job['state'] != 'queued':
                continue
            if job['path'].is_file():
                self._cache_hit(job)
                continue
            try:
                self._send(job['request'])
                job['state'] = 'generating'
                self.active = job_id
                self.active_job = job
                self.state = 'generating'
                self.trace.emit('job_dispatched', **job['context'], queue_ms=elapsed_ms(job['submitted']))
            except (OSError, ValueError) as error:
                job['state'], job['error'] = 'error', str(error)
                self.state, self.error = 'error', str(error)
                self.trace.emit('job_error', **job['context'], reason=type(error).__name__)
            break

    def _cache_hit(self, job):
        job['state'] = 'done'
        job['cache_hit'] = True
        job['ready_ns'] = monotonic_ns()
        if job['context']['purpose'] not in ('export', 'reference'):
            with wave.open(str(job['path']), 'rb') as source:
                if source.getnchannels() != 1 or source.getsampwidth() != 2:
                    raise ValueError('Unexpected cached WAV format')
                job['rate'] = source.getframerate()
                job['pcm'].extend(source.readframes(source.getnframes()))
        self.trace.emit('cache_hit', **job['context'], queue_ms=elapsed_ms(job['submitted']))

    def _complete_active(self, message):
        job = self.active_job
        if not job or message.get('id') != self.active:
            return
        kind = message['type']
        metrics = message.get('metrics', {})
        context = job['context']
        event = {'done': 'inference_complete', 'cancelled': 'inference_cancelled', 'error': 'inference_error'}[kind]
        self.trace.emit(event, **context, **metrics)
        if self.cancel_started is not None:
            self.trace.emit('cancellation_complete', **context, duration_ms=elapsed_ms(self.cancel_started),
                            outcome=kind)
        if self.active in self.jobs:
            job['state'], job['error'] = kind, message.get('error', '')
            job['ready_ns'] = monotonic_ns()
            job['inference_ms'] = metrics.get('inference_ms')
            job['audio_ms'] = metrics.get('audio_ms')
            if self.playback.job is job:
                self.playback.update()
        self.active = self.active_job = self.cancel_started = None
        if not self.closed:
            self.state = 'ready'
        self.condition.notify_all()

    def _packet(self, message):
        if message.get('id') != self.active:
            return
        job = self.jobs.get(self.active)
        if job is None:  # cancelled job: the partial is discarded by the worker
            return
        rate = message['rate']
        pcm = base64.b64decode(message['pcm'], validate=True)
        if rate <= 0 or (job['rate'] is not None and job['rate'] != rate):
            raise ValueError('Unexpected streaming sample rate')
        if message['offset'] != len(job['pcm']) // 2 or len(pcm) != message['frames'] * 2:
            raise ValueError('Missing or malformed audio packet')
        job['rate'] = rate
        job['pcm'].extend(pcm)
        self.trace.emit('audio_packet_received', **job['context'], packet_frames=message['frames'], packet_offset_frames=message['offset'], sample_rate=rate,
                        generated_ms=round(len(job['pcm']) * 500 / rate, 3), bytes=len(pcm),
                        packet_transfer_ms=elapsed_ms(message['sent_ns']))
        if self.playback.job is job:
            self.playback.update()

    def _read(self):
        try:
            for line in self.process.stdout:
                message = json.loads(line)
                with self.condition:
                    kind = message['type']
                    if kind == 'packet':
                        self._packet(message)
                    elif kind == 'trace':
                        context = self.active_job['context'] if self.active_job and message.get('id') == self.active else {}
                        self.trace.emit(message['event'], **context, **message.get('metrics', {}))
                    elif kind == 'fatal':
                        self.error = message['error']
                        if not self.closed:
                            self.state = 'error'
                        self.trace.emit('model_error', **message.get('metrics', {}))
                    elif kind == 'ready':
                        self.trace.emit('model_ready', **message.get('metrics', {}),
                                        startup_ms=elapsed_ms(self.trace.started_ns))
                        if not self.closed:
                            self.state = 'ready'
                    elif kind in ('done', 'error', 'cancelled'):
                        self._complete_active(message)
                    self._dispatch()
        except (OSError, ValueError) as error:
            with self.lock:
                self.error = str(error)
                self.trace.emit('worker_protocol_error', reason=type(error).__name__)
        finally:
            with self.condition:
                if self.active_job:
                    self.trace.emit('inference_interrupted', **self.active_job['context'],
                                    duration_ms=elapsed_ms(self.active_job['submitted']))
                    if self.cancel_started is not None:
                        self.trace.emit('cancellation_complete', **self.active_job['context'],
                                        duration_ms=elapsed_ms(self.cancel_started), outcome='worker_exit')
                self.active = self.active_job = self.cancel_started = None
                if not self.closed:
                    self.state = 'error'
                    self.error = self.error or 'Inference worker exited. Reopen the app to reload the model.'
                    for job in self.jobs.values():
                        if job['state'] in ('queued', 'generating'):
                            job['state'], job['error'] = 'error', self.error
                    self.trace.emit('worker_unexpected_exit')
                self.condition.notify_all()

    def new_document(self, document_id):
        if type(document_id) is not int or document_id <= 0:
            raise ValueError('Invalid document ID')
        with self.switch_lock, self.condition:
            if self.closed or document_id <= self.latest_document_id:
                return False
            started = monotonic_ns()
            self.switching = True
            old_document = self.document_id
            self.latest_document_id = document_id  # reject out-of-order document loads
            self.playback.detach()
            self._cancel_all('document')
            try:
                if not self.condition.wait_for(lambda: self.active is None or self.closed, timeout=20):
                    raise RuntimeError('The previous generation is still stopping. Please reopen the document.')
                if self.closed:
                    return False
                if self.state == 'error' and self.process and self.process.poll() is None:
                    raise RuntimeError('The inference worker is unavailable. Please reopen the app.')
                self.storage.remove(self.cache, 'document', old_document)
                self.cache = self.storage.document(document_id)
                self.document_id = document_id
                self.trace.emit('document_ready', document_id=document_id, duration_ms=elapsed_ms(started))
                return True
            finally:
                self.switching = False

    def submit(self, job_id, text, speaker, language, instruct, document_id=0, chunk_index=0,
               paragraph_index=0, run_id=0, purpose='demand', synthesis_mode='custom', reference_id=None, seed=None):
        if not isinstance(text, str) or not text.strip() or speech_units(text) > MAX_SECTION_UNITS:
            raise ValueError('Invalid or oversized speech section')
        if speaker not in SPEAKERS or language not in LANGUAGES or not isinstance(instruct, str) or len(instruct) > 2000:
            raise ValueError('Invalid voice settings')
        if not isinstance(job_id, str) or not job_id.isascii() or not job_id.isdigit() or len(job_id) > 20:
            raise ValueError('Invalid job ID')
        if any(type(value) is not int or value < 0 for value in (document_id, chunk_index, paragraph_index, run_id)) or purpose not in ('demand', 'prefetch', 'export', 'reference'):
            raise ValueError('Invalid speech context')
        if synthesis_mode not in MODES:
            raise ValueError('Invalid synthesis mode')
        voice = dict(speaker=speaker, language=language, instruct=instruct)
        reference = None
        if synthesis_mode == 'custom':
            reference_id = None
        else:
            if not self.base_model.is_dir():
                raise ValueError('Base model folder not found')
            if language not in TRANSCRIPTS:
                raise ValueError('Reference conditioning supports explicit English or Chinese')
            reference = self.references.get(reference_id, voice)
            if not reference['approved']:
                raise ValueError('Preview and approve a reference before reading')
        if purpose == 'reference' and (synthesis_mode != 'custom' or text != TRANSCRIPTS.get(language)):
            raise ValueError('Invalid reference generation')
        key = hashlib.sha256(json.dumps([self.fingerprint, str(self.base_model), synthesis_mode, reference_id,
                                       text, speaker, language, instruct, seed], ensure_ascii=False).encode()).hexdigest()
        with self.lock:
            if self.closed or self.state == 'error':
                raise RuntimeError(self.error or 'Application is closing')
            if self.switching or document_id != self.document_id:
                return {'cancelled': True}
            if job_id in self.jobs or job_id == self.active:
                raise ValueError('Duplicate request')
            path = self.cache / f'{key}.wav'
            started = monotonic_ns()
            context = dict(job_id=job_id, document_id=document_id, chunk_index=chunk_index,
                           section_index=chunk_index, paragraph_index=paragraph_index, run_id=run_id, purpose=purpose,
                           speaker=speaker, language=language.lower(), text_units=speech_units(text),
                           synthesis_mode=synthesis_mode, reference_id=reference_id,
                           instruction_id=hashlib.sha256((self.trace.session_id + instruct).encode()).hexdigest()[:16])
            request = dict(id=job_id, text=text, speaker=speaker, language=language, instruct=instruct,
                           destination=str(path), submitted_ns=started, stream_playback=purpose not in ('export', 'reference'),
                           synthesis_mode=synthesis_mode, reference=reference, seed=seed if seed is not None else SEED)
            job = dict(state='queued', path=path, request=request, context=context,
                       submitted=started, cache_hit=False, pcm=bytearray(), rate=None)
            self.jobs[job_id] = job
            self.trace.emit('job_queued', **context)
            if path.is_file():
                self._cache_hit(job)
            else:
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
                result['cache_hit'] = job['cache_hit']
                if job['cache_hit']:
                    with wave.open(str(job['path']), 'rb') as source:
                        result['audio_ms'] = round(source.getnframes() * 1000 / source.getframerate(), 3)
                else:
                    result['audio_ms'] = job.get('audio_ms')
                    result['inference_ms'] = job.get('inference_ms')
                if job['context']['purpose'] not in ('export', 'reference'):
                    started = monotonic_ns()
                    audio = job['path'].read_bytes()
                    result['audio'] = base64.b64encode(audio).decode('ascii')
                    self.trace.emit('audio_transfer_prepare', **job['context'], bytes=len(audio),
                                    encode_ms=elapsed_ms(started), ready_to_poll_ms=elapsed_ms(job['ready_ns'], started),
                                    cache_hit=job['cache_hit'])
            if state in ('done', 'error', 'cancelled'):
                self.jobs.pop(job_id, None)
            return result

    def stream_info(self, job_id):
        with self.lock:
            job = self.jobs.get(job_id)
            if job is None:
                return {'state': 'cancelled'}
            rate = job.get('rate')
            return {'state': job['state'], 'error': job.get('error', ''), 'cache_hit': job['cache_hit'],
                    'audio_ms': round(len(job['pcm']) * 500 / rate, 3) if rate else 0,
                    'inference_ms': job.get('inference_ms')}

    def select_stream(self, job_id, speed, wanted):
        with self.lock:
            job = self.jobs.get(job_id)
            if self.closed or job is None or job['context']['purpose'] in ('export', 'reference'):
                return {'state': 'cancelled'}
            return self.playback.select(job, speed, wanted)

    def stream_control(self, job_id, action, value=None):
        with self.lock:
            if self.closed or self.playback.job is not self.jobs.get(job_id) or self.playback.job is None:
                return {'state': 'cancelled'}
            if action == 'pause':
                return self.playback.set_wanted(False)
            if action == 'resume':
                return self.playback.set_wanted(True)
            if action == 'seek':
                return self.playback.seek(value)
            if action == 'speed':
                return self.playback.set_speed(value)
            if action == 'status':
                return self.playback.update()
            raise ValueError('Unknown playback control')

    def cancel(self, job_ids, reason='stop'):
        with self.lock:
            for job_id in job_ids:
                job = self.jobs.pop(job_id, None)
                if job is not None and self.playback.job is job:
                    self.playback.detach()
                if self.active == job_id and self.cancel_started is None and self.process and self.process.poll() is None:
                    self.cancel_started = monotonic_ns()
                    self.trace.emit('cancellation_requested', **self.active_job['context'], reason=reason, active=True)
                    try:
                        self._send({'type': 'cancel', 'id': job_id})
                    except (OSError, ValueError):
                        pass
                elif job and job['state'] == 'queued':
                    self.trace.emit('cancellation_requested', **job['context'], reason=reason, active=False)
                    self.trace.emit('cancellation_complete', **job['context'], duration_ms=0, outcome='queued')

    def _cancel_all(self, reason):
        ids = list(self.jobs)
        if self.active is not None and self.active not in ids:
            ids.append(self.active)
        self.cancel(ids, reason)
        while not self.pending.empty():
            self.pending.get_nowait()

    def generate_reference(self, job_id, voice):
        transcript = TRANSCRIPTS.get(voice['language'])
        if not transcript:
            raise ValueError('Select English or Chinese to generate a reference')
        return self.submit(job_id, transcript, voice['speaker'], voice['language'], voice['instruct'],
                           document_id=self.document_id, purpose='reference', seed=secrets.randbits(31))

    def save_reference(self, job_id):
        with self.lock:
            job = self.jobs.get(job_id)
            if not job or job['state'] != 'done' or job['context']['purpose'] != 'reference':
                raise ValueError('No completed reference generation')
            request = job['request']
            entry = self.references.save(job['path'], request, request['text'])
            self.jobs.pop(job_id)
            job['path'].unlink(missing_ok=True)
            return {key: entry[key] for key in ('id', 'created', 'approved', 'transcript', 'seconds')}

    def export(self, keys, destination, document_id=None):
        if not keys or any(not isinstance(key, str) or len(key) != 64 or any(c not in '0123456789abcdef' for c in key) for key in keys):
            raise ValueError('Invalid audio export')
        destination = Path(destination)
        if destination.suffix.lower() != '.wav':
            destination = destination.with_name(destination.name + '.wav')
        if self.storage.protected(destination) or destination.resolve().is_relative_to(self.model) or destination.resolve().is_relative_to(self.base_model) or destination.resolve().is_relative_to(self.references.root.resolve()):
            raise ValueError('Choose an export destination outside temporary audio and model directories')
        with self.lock:
            if self.closed or self.switching or (document_id is not None and document_id != self.document_id):
                raise RuntimeError('The document has changed')
            started = monotonic_ns()
            # A unique partial in the chosen folder never overwrites another export or user file.
            with tempfile.NamedTemporaryFile(prefix='.qwen-export-', suffix='.partial', dir=destination.parent, delete=False) as file:
                temp = Path(file.name)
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
                    audio_ms = round(output.getnframes() * 1000 / params[2], 3)
                temp.replace(destination)
                self.trace.emit('audio_export', document_id=self.document_id, chunks=len(keys),
                                duration_ms=elapsed_ms(started), audio_ms=audio_ms)
            finally:
                temp.unlink(missing_ok=True)

    def close(self):
        with self.close_lock:
            with self.condition:
                if self.closed:
                    return
                started = monotonic_ns()
                self.trace.emit('shutdown_start', worker_active=self.active is not None)
                self.trace.finish_frontend()
                self.closed = True
                self.state = 'closing'
                self.playback.close()
                self._cancel_all('shutdown')
                self.condition.notify_all()
                process = self.process
            try:
                if process is not None:
                    terminated = monotonic_ns()
                    method = 'already_exited'
                    if process.poll() is None:
                        method = 'graceful'
                        try:
                            self._send({'type': 'quit'})
                        except (OSError, ValueError):
                            pass
                        try:
                            process.wait(timeout=2)
                        except subprocess.TimeoutExpired:
                            method = 'terminate'
                            try:
                                os.killpg(process.pid, signal.SIGTERM)
                                process.wait(timeout=1)
                            except subprocess.TimeoutExpired:
                                method = 'kill'
                                os.killpg(process.pid, signal.SIGKILL)
                                process.wait(timeout=2)
                            except ProcessLookupError:
                                process.wait(timeout=2)
                    process.stdin.close()
                    if self.reader:
                        self.reader.join(timeout=2)
                    process.stdout.close()
                    self.trace.emit('worker_terminated', pid=process.pid, exit_code=process.returncode,
                                    method=method, duration_ms=elapsed_ms(terminated))
                self.storage.remove(self.storage.session, 'shutdown')
            except (OSError, subprocess.TimeoutExpired) as error:
                # Preserve the cache if the worker could still be writing. Its inherited lease
                # prevents the next session from recovering it until the worker actually exits.
                self.trace.emit('shutdown_error', reason=type(error).__name__)
            finally:
                self.trace.emit('shutdown_complete', duration_ms=elapsed_ms(started))
                self.trace.finish()
                self.lease.close()
