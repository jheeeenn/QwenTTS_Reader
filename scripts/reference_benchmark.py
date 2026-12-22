#!/usr/bin/env python3
"""Sequential, offline A/B/C test with retained reference candidates and recordings."""
import argparse
import json
import os
import shutil
import sys
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from audio_cache import SessionLease
from generation_profile import generate_audio
from reference_conditioning import ReferenceConditioner, ReferenceStore, TRANSCRIPTS
from settings import STYLES, model_path, base_model_path
from markdown_doc import parse_markdown
from acoustic_benchmark import acoustic_features

RUNTIME = ROOT / '.runtime'
OUTPUT = RUNTIME / 'reference-ab'
MODES = {'A': 'custom', 'B': 'embedding', 'C': 'icl'}


def write(path, data, rate):
    with wave.open(str(path), 'wb') as out:
        out.setparams((1, 2, rate, 0, 'NONE', 'not compressed'))
        out.writeframes(data)


def render(model, mx, np, folder, name, text, voice, mode, conditioner=None, reference=None):
    mx.reset_peak_memory()
    start = time.monotonic()
    metadata = conditioner.prepare(model, reference) if conditioner else {}
    gen = (conditioner.generate(model, mx, text, voice['language'], mode, reference) if conditioner
           else generate_audio(model, mx, text, voice['speaker'], voice['language'], voice['instruct']))
    packets, times, tokens = [], [], 0
    for result in gen:
        rate = int(result.sample_rate)
        pcm = (np.clip(np.asarray(result.audio).reshape(-1), -1, 1) * 32767).astype('<i2').tobytes()
        packets.append(pcm)
        times.append((time.monotonic() - start, len(pcm) / 2 / rate))
        tokens += result.token_count
    elapsed = time.monotonic() - start
    data = b''.join(packets)
    duration = len(data) / 2 / rate
    write(folder / (name + '.wav'), data, rate)
    samples = np.frombuffer(data, dtype='<i2').astype(np.float32) / 32768
    _, pitch = acoustic_features(samples, rate)
    max_tokens = (model.generate_config or {}).get('max_new_tokens') or 2048
    # Simulated audio clock at the selected playback rate, with initial 1-second
    # packet buffer. Actual native playback is validated separately.
    buffered, underrun, previous = 0., 0., times[0][0]
    for at, seconds in times:
        remaining = buffered - (at - previous) * 1.25
        underrun += max(0., -remaining) / 1.25
        buffered = max(0., remaining) + seconds
        previous = at
    row = dict(audio_seconds=duration, inference_seconds=elapsed, first_yield_seconds=times[0][0],
               rtf=elapsed / duration, peak_bytes=mx.get_peak_memory(), tokens=tokens,
               ended_below_limit=tokens < max_tokens, packets=len(packets),
               simulated_buffering_seconds=underrun, median_pitch_hz=pitch,
               rms_db=float(20 * np.log10(max(1e-8, np.sqrt(np.mean(samples * samples))))),
               text_characters=len(text), characters_per_second=len(text)/duration, **metadata)
    print(name, 'audio', round(duration, 2), 'first', round(times[0][0], 2),
          'rtf', round(row['rtf'], 3), 'peak GB', round(row['peak_bytes']/1e9, 2), flush=True)
    return row, data, rate


def run(folder, phase):
    os.environ.update(HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1', HF_HUB_DISABLE_TELEMETRY='1')
    import mlx.core as mx
    import numpy as np
    from mlx_audio.tts.utils import load_model
    folder.mkdir(parents=True, exist_ok=True)
    report_file = folder / 'results.json'
    report = json.loads(report_file.read_text()) if report_file.exists() else {'references': {}, 'cases': {}}
    lease = SessionLease(RUNTIME)
    try:
        start = time.monotonic()
        model = load_model(model_path() if phase == 'custom' else base_model_path())
        report[phase+'_model_load_seconds'] = time.monotonic() - start
        print(phase, 'model ready', report[phase+'_model_load_seconds'], flush=True)
        store = ReferenceStore(RUNTIME)
        if phase == 'profile':
            profile = {}
            for language in TRANSCRIPTS:
                voice = dict(speaker='vivian', language=language, instruct=STYLES['calm'])
                ref = store.get(report['references'][language]['id'], voice)
                conditioner = ReferenceConditioner()
                metrics = conditioner.prepare(model, ref)
                for component, compute in (
                    ('speaker_embedding', lambda: model.extract_speaker_embedding(conditioner.audio)),
                    ('reference_codec', lambda: model.speech_tokenizer.encode(conditioner.audio[None, None, :]))
                ):
                    times = []
                    for _ in range(2):
                        start = time.monotonic()
                        value = compute()
                        mx.eval(value)
                        times.append((time.monotonic()-start)*1000)
                    metrics[component+'_ms'] = times
                profile[language] = metrics
                print(language, metrics, flush=True)
            (folder/'conditioning-overhead.json').write_text(json.dumps(profile, indent=2))
            return
        for language in TRANSCRIPTS:
            voice = dict(speaker='vivian', language=language, instruct=STYLES['calm'])
            if phase == 'custom':
                row, _, _ = render(model, mx, np, folder, language+'-reference', TRANSCRIPTS[language], voice, 'custom')
                ref = store.save(folder / (language+'-reference.wav'), voice, TRANSCRIPTS[language])
                report['references'][language] = {'id': ref['id'], 'metrics': row}
            else:
                ref = store.get(report['references'][language]['id'], voice)
            conditioner = ReferenceConditioner() if phase == 'base' else None
            for label in ('A',) if phase == 'custom' else ('B','C'):
                for length in ('short','long'):
                    doc = parse_markdown((ROOT / 'tests' / 'fixtures' / f'reference-{language.lower()}-{length}.md').read_text())
                    sections = doc['sections']
                    assert len(sections) >= 2
                    rows, audio = [], []
                    for i, section in enumerate(sections):
                        row, data, rate = render(model, mx, np, folder, f'{language}-{length}-{label}-{i+1}',
                                                 section['text'], voice, MODES[label], conditioner, ref)
                        rows.append(row)
                        audio.append(data)
                    write(folder / f'{language}-{length}-{label}-joined.wav', b''.join(audio), rate)
                    report['cases'][f'{language}-{length}-{label}'] = rows
                    report_file.write_text(json.dumps(report, indent=2))
        report_file.write_text(json.dumps(report, indent=2))
    finally:
        lease.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('phase', choices=['custom', 'base', 'profile', 'clean'])
    parser.add_argument('run', help='Run name such as run-20261222')
    args = parser.parse_args()
    if not args.run.startswith('run-') or '/' in args.run or '..' in args.run:
        parser.error('Invalid run directory')
    folder = OUTPUT / args.run
    if args.phase == 'clean':
        if OUTPUT.is_symlink() or folder.is_symlink():
            raise RuntimeError('Unexpected output symlink')
        lease = SessionLease(RUNTIME)
        try:
            shutil.rmtree(folder)
        finally:
            lease.close()
    else:
        run(folder, args.phase)
