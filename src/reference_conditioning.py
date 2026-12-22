"""Reusable reference storage and native Qwen3-TTS conditioning for a single model owner."""
import hashlib
import json
import re
import shutil
import time
import uuid
import wave
from pathlib import Path

from generation_profile import SAMPLING, SEED

MODES = {'custom': 'CustomVoice (baseline)', 'embedding': 'Base · speaker embedding', 'icl': 'Base · reference + transcript'}
TRANSCRIPTS = {
    'English': 'Take a moment to settle in. The light is soft, and there is plenty of time to notice the small things around us. Breathe easily, and let each thought arrive in its own time.',
    'Chinese': '请慢慢安静下来。窗外的光线很柔和，我们有足够的时间，去留意身边那些细小的变化。轻轻地呼吸，让每一个念头自然地出现。',
}
ID = re.compile(r'[0-9a-f]{32}\Z')


def voice_key(voice):
    return hashlib.sha256(json.dumps([voice['speaker'], voice['language'], voice['instruct']],
                                    ensure_ascii=False).encode()).hexdigest()


class ReferenceStore:
    """Immutable recordings and separate approval markers; no temporary audio is stored here."""

    def __init__(self, runtime):
        self.root = Path(runtime) / 'references'

    def _directory(self):
        if self.root.is_symlink():
            raise ValueError('Reference directory must not be a symlink')
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        return self.root

    def _path(self, reference_id, suffix):
        if not isinstance(reference_id, str) or not ID.fullmatch(reference_id):
            raise ValueError('Invalid reference ID')
        path = self._directory() / (reference_id + suffix)
        if path.is_symlink():
            raise ValueError('Invalid reference file')
        return path

    def get(self, reference_id, voice=None):
        path = self._path(reference_id, '.json')
        metadata = json.loads(path.read_text(encoding='utf-8'))
        audio = self._path(reference_id, '.wav')
        if (metadata.get('id') != reference_id or not audio.is_file() or
                (voice is not None and metadata['voice_key'] != voice_key(voice))):
            raise ValueError('Reference does not match the selected voice')
        return dict(metadata, audio=str(audio), approved=self._path(reference_id, '.approved').is_file())

    def list(self, voice):
        if voice['language'] not in TRANSCRIPTS:
            return []
        results = []
        for path in self._directory().glob('*.json'):
            try:
                entry = self.get(path.stem, voice)
                results.append({key: entry[key] for key in ('id', 'created', 'approved', 'transcript', 'seconds')})
            except (OSError, ValueError, KeyError):
                continue
        return sorted(results, key=lambda item: item['created'], reverse=True)

    def save(self, source, voice, transcript):
        if voice['language'] not in TRANSCRIPTS or transcript != TRANSCRIPTS[voice['language']]:
            raise ValueError('Reference transcript must match the known reading prompt')
        with wave.open(str(source), 'rb') as wav:
            if wav.getframerate() != 24000 or wav.getnchannels() != 1 or wav.getsampwidth() != 2 or not wav.getnframes():
                raise ValueError('Reference must be nonempty mono 24 kHz PCM16')
            seconds = wav.getnframes() / wav.getframerate()
        reference_id = uuid.uuid4().hex
        audio = self._path(reference_id, '.wav')
        metadata = self._path(reference_id, '.json')
        temporary = metadata.with_suffix('.json.partial')
        audio_partial = audio.with_suffix('.wav.partial')
        try:
            shutil.copyfile(source, audio_partial)
            audio_partial.replace(audio)
            temporary.write_text(json.dumps(dict(id=reference_id, created=time.time(), seconds=seconds,
                                                  voice_key=voice_key(voice), transcript=transcript,
                                                  speaker=voice['speaker'], language=voice['language'],
                                                  instruct=voice['instruct']), ensure_ascii=False, indent=2))
            temporary.replace(metadata)
        except BaseException:
            audio.unlink(missing_ok=True)
            audio_partial.unlink(missing_ok=True)
            temporary.unlink(missing_ok=True)
            raise
        return self.get(reference_id, voice)

    def approve(self, reference_id, voice):
        self.get(reference_id, voice)
        self._path(reference_id, '.approved').touch(mode=0o600)


class ReferenceConditioner:
    """Retain one decoded reference per loaded Base model; MLX owns the native ICL code cache."""

    def __init__(self):
        self.reference_id = None
        self.audio = None

    def prepare(self, model, reference):
        if not model.speaker_encoder:
            raise RuntimeError('Base speaker encoder unavailable')
        changed = self.reference_id != reference['id']
        started = time.monotonic()
        if changed:
            from mlx_audio.utils import load_audio
            self.audio = load_audio(reference['audio'], sample_rate=model.sample_rate)
            self.reference_id = reference['id']
            # MLX Audio 0.6.12 caches reference codec tokens and transcript token IDs.
            # Bound that native cache when the fixed reference changes.
            cache = getattr(model, '_icl_cache', None)
            if cache is not None:
                cache.clear()
        cache = getattr(model, '_icl_cache', {})
        return {'reference_load_ms': (time.monotonic() - started) * 1000,
                'reference_waveform_reused': not changed, 'icl_codes_cached': bool(cache)}

    def generate(self, model, mx, text, language, mode, reference):
        if mode not in ('embedding', 'icl') or language != reference['language']:
            raise ValueError('Reference conditioning mode or language does not match')
        if self.reference_id != reference['id']:
            raise RuntimeError('Reference must be prepared before generation')
        if mode == 'icl' and not model.speech_tokenizer.has_encoder:
            raise RuntimeError('ICL requires the speech tokenizer encoder')
        mx.random.seed(SEED)
        return model.generate(text=text, lang_code=language.lower(), ref_audio=self.audio,
                              ref_text=reference['transcript'] if mode == 'icl' else None,
                              split_pattern='', stream=True, streaming_interval=1.0,
                              verbose=False, **SAMPLING)
