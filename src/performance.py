"""One JSON-lines writer per application session. Only timings and opaque IDs are logged."""
import json
import math
import threading
import time
from collections import Counter
from datetime import datetime, timezone
from uuid import uuid4


LOG_FILE_BYTES = 1_000_000
LOG_FILE_COUNT = 5
FRONTEND_EVENTS = {
    'ui_ready', 'play_request', 'prefetch_start', 'prefetch_complete', 'prefetch_plan',
    'audio_transfer', 'audio_decode', 'playback_start', 'playback_end',
    'playback_pause', 'playback_stop', 'inter_chunk_buffer', 'inter_packet_buffer', 'audio_underrun', 'prefetch_cancelled', 'play_request_cancelled',
}
FRONTEND_NUMBERS = {
    'document_id', 'chunk_index', 'section_index', 'paragraph_index', 'run_id', 'client_monotonic_ms', 'client_epoch_ms',
    'duration_ms', 'ttfa_ms', 'buffer_ms', 'transfer_ms', 'decode_ms', 'audio_ms',
    'position_ms', 'speed', 'bytes', 'prefetch_ms', 'buffered_ms', 'target_buffer_ms',
    'estimated_inference_ms', 'estimated_next_audio_ms', 'ready_chunks', 'rtf', 'underruns',
}
FRONTEND_LABELS = {
    'reason': {'play', 'resume', 'navigation', 'ended', 'pause', 'stop', 'document', 'error', 'settings'},
    'purpose': {'demand', 'prefetch', 'export'},
}


def monotonic_ns():
    return time.monotonic_ns()


def elapsed_ms(start_ns, end_ns=None):
    return round(((monotonic_ns() if end_ns is None else end_ns) - start_ns) / 1_000_000, 3)


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


class PerformanceLog:
    def __init__(self, runtime, started_ns=None):
        self.path = runtime / 'performance.log'
        self.session_id = uuid4().hex
        self.started_ns = started_ns if started_ns is not None else monotonic_ns()
        self.lock = threading.Lock()
        self.counts = Counter()
        self.metrics = {}
        self.playback = {}
        self.play_requests = {}
        self.closed = False
        self.frontend_closed = False
        self.emit('application_start', entry_monotonic_ms=round(self.started_ns / 1_000_000, 3))

    def _write(self, record):
        line = (json.dumps(record, ensure_ascii=True, separators=(',', ':'), allow_nan=False) + '\n').encode()
        if self.path.exists() and self.path.stat().st_size + len(line) > LOG_FILE_BYTES:
            oldest = self.path.with_name(f'{self.path.name}.{LOG_FILE_COUNT - 1}')
            oldest.unlink(missing_ok=True)
            for index in range(LOG_FILE_COUNT - 2, 0, -1):
                previous = self.path.with_name(f'{self.path.name}.{index}')
                if previous.exists():
                    previous.replace(self.path.with_name(f'{self.path.name}.{index + 1}'))
            self.path.replace(self.path.with_name(f'{self.path.name}.1'))
        # Unbuffered append means a forced exit loses at most the in-flight record.
        with self.path.open('ab') as stream:
            stream.write(line)

    def _record(self, event, fields):
        self._write({'timestamp': timestamp(), 'monotonic_ms': round(monotonic_ns() / 1_000_000, 3),
                     'session_id': self.session_id, 'event': event, **fields})
        self.counts[event] += 1
        for key, value in fields.items():
            if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
                continue
            if not (key.endswith('_ms') and key not in {'client_monotonic_ms', 'client_epoch_ms', 'entry_monotonic_ms', 'worker_monotonic_ms', 'position_ms'}
                    or key == 'rtf' or key.startswith('mlx_') and key.endswith('_bytes')):
                continue
            metric = self.metrics.setdefault(f'{event}.{key}', [0, 0.0, value, value])
            metric[0] += 1
            metric[1] += value
            metric[2] = min(metric[2], value)
            metric[3] = max(metric[3], value)

    def emit(self, event, **fields):
        with self.lock:
            if not self.closed:
                self._record(event, fields)

    def frontend(self, event, fields):
        if event not in FRONTEND_EVENTS or not isinstance(fields, dict):
            return
        clean = {key: value for key, value in fields.items() if key in FRONTEND_NUMBERS
                 and type(value) in (int, float) and math.isfinite(value) and value >= 0}
        for key, choices in FRONTEND_LABELS.items():
            if isinstance(fields.get(key), str) and fields[key] in choices:
                clean[key] = fields[key]
        job_id = fields.get('job_id')
        if isinstance(job_id, str) and job_id.isascii() and job_id.isdigit() and len(job_id) <= 20:
            clean['job_id'] = job_id
        if isinstance(fields.get('cache_hit'), bool):
            clean['cache_hit'] = fields['cache_hit']
        if event == 'ui_ready':
            clean['startup_ms'] = elapsed_ms(self.started_ns)
        with self.lock:
            if self.closed or self.frontend_closed:
                return
            self._record(event, {'source': 'frontend', **clean})
            self._track_playback(event, clean)

    def _track_playback(self, event, fields):
        run = (fields.get('document_id'), fields.get('run_id'))
        job = (*run, fields.get('job_id'))
        now = monotonic_ns()
        if event == 'play_request':
            self.play_requests[run] = (now, fields)
        elif event == 'play_request_cancelled':
            self.play_requests.pop(run, None)
        elif event == 'playback_start':
            if 'ttfa_ms' in fields:
                self.play_requests.pop(run, None)
            previous = self.playback.get(job, (None, 0, fields))
            self.playback[job] = (now, previous[1], fields)
        elif event == 'playback_pause' and job in self.playback:
            start, played, original = self.playback[job]
            if start is not None:
                self.playback[job] = (None, played + elapsed_ms(start, now), original)
        elif event == 'playback_end':
            self.playback.pop(job, None)

    def finish_frontend(self):
        """The native window can disappear before WebKit sends its final events."""
        with self.lock:
            self.frontend_closed = True
            now = monotonic_ns()
            for start, fields in self.play_requests.values():
                context = {key: value for key, value in fields.items() if key in {'document_id', 'chunk_index', 'section_index', 'paragraph_index', 'run_id'}}
                self._record('play_request_cancelled', {'source': 'backend', **context, 'reason': 'shutdown',
                                                       'observed_duration_ms': elapsed_ms(start, now)})
            for start, played, fields in self.playback.values():
                context = {key: value for key, value in fields.items() if key in {'document_id', 'chunk_index', 'section_index', 'paragraph_index', 'run_id', 'job_id', 'purpose'}}
                if start is not None:
                    played += elapsed_ms(start, now)
                self._record('playback_end', {'source': 'backend', **context, 'reason': 'shutdown',
                                             'observed_duration_ms': round(played, 3)})
            self.play_requests.clear()
            self.playback.clear()

    def finish(self):
        with self.lock:
            if self.closed:
                return
            aggregate = {key: {'count': count, 'total': round(total, 3), 'mean': round(total / count, 3),
                               'min': minimum, 'max': maximum}
                         for key, (count, total, minimum, maximum) in self.metrics.items()}
            inference = self.metrics.get('inference_complete.inference_ms')
            audio = self.metrics.get('inference_complete.audio_ms')
            overall_rtf = round(inference[1] / audio[1], 4) if inference and audio and audio[1] else None
            self._record('session_summary', {'duration_ms': elapsed_ms(self.started_ns),
                                            'counts': dict(self.counts), 'metrics': aggregate,
                                            'overall_rtf': overall_rtf})
            self.closed = True
