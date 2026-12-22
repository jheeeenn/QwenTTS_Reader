"""Bounded PCM playback on the native AVAudioEngine graph, independent of synthesis sections."""
import ctypes as C
import math
from pathlib import Path

from settings import RUNTIME


class NativeAudio:
    def __init__(self, rate):
        source = Path(__file__).resolve()
        bundled = source.parents[2] / 'Frameworks' / 'libQwenPlayback.dylib'
        library = bundled if source.parents[1].name == 'Resources' else RUNTIME / 'libQwenPlayback.dylib'
        self.lib = C.CDLL(str(library))
        handle = C.c_void_p
        u64p = C.POINTER(C.c_uint64)
        signatures = {
            'create': ([C.c_double], handle),
            'reset': ([handle], None),
            'append': ([handle, C.c_void_p, C.c_uint32], C.c_int),
            'start': ([handle], C.c_int),
            'pause': ([handle], None),
            'speed': ([handle, C.c_double], None),
            'snapshot': ([handle, u64p, u64p, u64p], None),
            'destroy': ([handle], None),
        }
        for name, (arguments, result) in signatures.items():
            method = getattr(self.lib, f'qwen_player_{name}')
            method.argtypes, method.restype = arguments, result
        self.handle = self.lib.qwen_player_create(rate)
        if not self.handle:
            raise RuntimeError('Unable to create the native audio output')

    def append(self, pcm):
        if not self.lib.qwen_player_append(self.handle, C.cast(C.c_char_p(pcm), C.c_void_p), len(pcm) // 2):
            raise RuntimeError('Unable to schedule the audio packet')

    def start(self):
        if not self.lib.qwen_player_start(self.handle):
            raise RuntimeError('Unable to start the audio device')

    def pause(self):
        self.lib.qwen_player_pause(self.handle)

    def reset(self):
        self.lib.qwen_player_reset(self.handle)

    def speed(self, speed):
        self.lib.qwen_player_speed(self.handle, speed)

    def snapshot(self):
        position, played, scheduled = C.c_uint64(), C.c_uint64(), C.c_uint64()
        self.lib.qwen_player_snapshot(self.handle, C.byref(position), C.byref(played), C.byref(scheduled))
        return position.value, played.value, scheduled.value

    def close(self):
        if self.handle:
            self.lib.qwen_player_destroy(self.handle)
            self.handle = None


class StreamPlayback:
    """The Engine lock serializes this controller with worker packet delivery and UI commands."""
    def __init__(self, output_factory=NativeAudio):
        self.output_factory = output_factory
        self.output = None
        self.rate = None
        self.job = None
        self.wanted = False
        self.speed = 1.0
        self.state = 'idle'
        self.error = ''
        self.base = 0
        self.position = 0
        self.scheduled = 0
        self.started = False
        self.underruns = 0
        self.starts = 0
        self.render_start = 0

    @staticmethod
    def validate_speed(value):
        speed = float(value)
        if not math.isfinite(speed) or not 0.5 <= speed <= 2.0:
            raise ValueError('Invalid playback speed')
        return speed

    def select(self, job, speed, wanted=True):
        self.detach()
        self.job = job
        self.speed = self.validate_speed(speed)
        if self.output:
            self.output.speed(self.speed)
        self.wanted = bool(wanted)
        self.state = 'buffering' if self.wanted else 'paused'
        self.starts = self.underruns = 0
        return self.update()

    def _reset_at(self, frame):
        if self.output:
            self.output.reset()
        self.base = self.position = self.scheduled = frame
        self.started = False

    def detach(self):
        self._reset_at(0)
        self.job = None
        self.wanted = False
        self.state = 'idle'
        self.error = ''

    def close(self):
        self.detach()
        if self.output:
            self.output.close()
            self.output = None
        self.rate = None

    def set_wanted(self, wanted):
        self.wanted = bool(wanted)
        if self.job is None:
            return self.status()
        if not self.wanted:
            if self.output and self.started:
                self.position = self.base + self.output.snapshot()[0]
                self.output.pause()
            self.started = False
            self.state = 'paused'
        elif self.state == 'paused':
            self.state = 'buffering'
        return self.update()

    def set_speed(self, value):
        self.speed = self.validate_speed(value)
        if self.output:
            self.output.speed(self.speed)
        return self.update()

    def seek(self, position_ms):
        if self.job is None:
            return self.status()
        position_ms = float(position_ms)
        if not math.isfinite(position_ms):
            raise ValueError('Invalid seek position')
        available = len(self.job['pcm']) // 2
        rate = self.job.get('rate') or 0
        frame = min(available, max(0, round(position_ms * rate / 1000)))
        self._reset_at(frame)
        self.state = 'buffering' if self.wanted else 'paused'
        return self.update()

    def _prepare_output(self, rate):
        if self.output and self.rate != rate:
            self.output.close()
            self.output = None
        if not self.output:
            self.output = self.output_factory(rate)
            self.rate = rate
            self.output.speed(self.speed)

    def update(self):
        if self.job is None or self.state in ('error', 'ended'):
            return self.status()
        job = self.job
        if job['state'] in ('error', 'cancelled'):
            self._reset_at(self.position)
            self.error = job.get('error') or 'Speech generation stopped'
            self.state = 'error'
            return self.status()
        rate = job.get('rate')
        if not rate:
            return self.status()
        available = len(job['pcm']) // 2
        complete = job['state'] == 'done'
        try:
            self._prepare_output(rate)
            render, played, scheduled = self.output.snapshot()
            self.position = self.base + render
            drained = scheduled > 0 and played >= scheduled
            if drained and self.scheduled >= available and complete:
                self.position = available
                self.output.pause()
                self.started = False
                self.state = 'ended'
                return self.status()
            if drained and self.started:
                # The output actually consumed every scheduled frame. Rebase at
                # the exact end before resuming so a late packet cannot be lost.
                self.underruns += 1
                self._reset_at(self.scheduled)
                self.state = 'buffering'
            if self.started and scheduled and render >= scheduled and not drained and self.scheduled < available:
                # The player has rendered the last scheduled source frame but the
                # downstream device has not confirmed playback. Avoid scheduling
                # a late packet onto an already elapsed player timeline.
                return self.status()
            # Keep only a bounded output-device queue; the source section remains
            # seekable in its PCM buffer. Supply adjacent packets ahead of rendering.
            limit = min(available, self.position + round(rate * max(12, 8 * self.speed)))
            while self.scheduled < limit:
                end = min(limit, self.scheduled + rate)
                self.output.append(bytes(job['pcm'][2 * self.scheduled:2 * end]))
                self.scheduled = end
            if self.wanted and not self.started:
                buffered = self.scheduled - self.position
                threshold_seconds = 0.9 * self.speed if not self.underruns else min(5.0, 1.8 * self.speed + .6 * self.underruns)
                if buffered > 0 and (buffered >= round(rate * threshold_seconds) or complete):
                    self.render_start = self.position
                    self.output.start()
                    self.started = True
                    self.starts += 1
                    self.state = 'starting'
                else:
                    self.state = 'buffering'
            if self.wanted and self.started and self.position > self.render_start:
                self.state = 'playing'
            if not self.wanted:
                self.state = 'paused'
            if complete and self.position >= available and not self.started:
                self.state = 'ended'
        except (OSError, RuntimeError, ValueError) as error:
            if self.output:
                self.output.reset()
            self.error = str(error)
            self.state = 'error'
        return self.status()

    def status(self):
        job = self.job
        rate = job.get('rate') if job else None
        frames = len(job['pcm']) // 2 if job else 0
        return {'state': self.state, 'error': self.error, 'position_ms': round(self.position * 1000 / rate, 3) if rate else 0,
                'audio_ms': round(frames * 1000 / rate, 3) if rate else 0,
                'buffer_ms': round(max(0, frames - self.position) * 1000 / rate / self.speed, 3) if rate else 0,
                'complete': bool(job and job['state'] == 'done'), 'underruns': self.underruns, 'starts': self.starts,
                'speed': self.speed, 'job_id': job['request']['id'] if job else None}
