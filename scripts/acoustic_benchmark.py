#!/usr/bin/env python3
"""Reproducible local Qwen sampling/chunking A/B. No extra models or downloads."""
import argparse
import itertools
import json
import os
import re
import shutil
import sys
import time
import wave
from pathlib import Path
from statistics import mean, median, pstdev

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'src'))
from audio_cache import SessionLease
from markdown_doc import parse_markdown
from settings import model_path, STYLES

OUTPUT = ROOT / '.runtime' / 'acoustic-ab'
PROFILES = {
    'default': {},
    'moderate': {'temperature': .65, 'top_k': 40, 'top_p': .95, 'repetition_penalty': 1.05},
    'low': {'temperature': .35, 'top_k': 20, 'top_p': .90, 'repetition_penalty': 1.05},
}


def clean():
    if OUTPUT.is_symlink():
        raise RuntimeError('Unexpected A/B output symlink')
    if OUTPUT.exists():
        lease = SessionLease(ROOT / '.runtime')
        try:
            for path in OUTPUT.iterdir():
                if re.fullmatch(r'run-[0-9]{8}-[0-9]{6}', path.name) and path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path)
        finally:
            lease.close()
    print('Removed retained acoustic benchmark runs.')


def write_wav(path, samples, rate):
    import numpy as np
    with wave.open(str(path), 'wb') as output:
        output.setparams((1, 2, int(rate), 0, 'NONE', 'not compressed'))
        output.writeframes((np.clip(samples, -1, 1) * 32767).astype('<i2').tobytes())


def acoustic_features(samples, rate):
    """Voiced-ish frame cepstral centroid and pitch proxy, not a speaker embedding."""
    import numpy as np
    from scipy.fft import dct
    from scipy.signal import correlate, get_window
    size, hop, fft = int(rate * .035), int(rate * .015), 2048
    frames = np.lib.stride_tricks.sliding_window_view(np.pad(samples, (0, max(0, size-len(samples)))), size)[::hop]
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    frames = frames[rms > max(0.007, np.percentile(rms, 90) * .12)]
    if not len(frames):
        return [], None
    windowed = (frames - frames.mean(axis=1, keepdims=True)) * get_window('hann', size)
    power = np.abs(np.fft.rfft(windowed, fft)) ** 2
    frequencies = np.fft.rfftfreq(fft, 1 / rate)
    mel = lambda hz: 2595 * np.log10(1 + hz / 700)
    hz = lambda value: 700 * (10 ** (value / 2595) - 1)
    edges = hz(np.linspace(mel(80), mel(min(8000, rate / 2)), 42))
    filters = np.array([np.maximum(0, np.minimum((frequencies-left)/(center-left), (right-frequencies)/(right-center)))
                        for left, center, right in zip(edges, edges[1:], edges[2:])])
    cepstra = dct(np.log(np.maximum(power @ filters.T, 1e-12)), type=2, norm='ortho', axis=1)[:, 1:14]
    pitches = []
    for frame in windowed:
        corr = correlate(frame, frame, mode='full', method='fft')[size-1:]
        lo, hi = rate // 440, min(rate // 65, len(corr)-1)
        lag = lo + int(np.argmax(corr[lo:hi]))
        if corr[0] > 0 and corr[lag] / corr[0] > .48:
            pitches.append(rate / lag)
    return cepstra.mean(axis=0).tolist(), median(pitches) if pitches else None


def similarity(left, right):
    import numpy as np
    a, b = np.asarray(left['cepstral_centroid']), np.asarray(right['cepstral_centroid'])
    return float(np.dot(a,b)/(np.linalg.norm(a)*np.linalg.norm(b))) if len(a) and len(b) else None


def summarize(rows):
    durations = [row['seconds'] for row in rows]
    rates = [row['linguistic_units'] / row['seconds'] for row in rows]
    pairs = [similarity(a,b) for a,b in itertools.combinations(rows, 2)]
    pairs = [score for score in pairs if score is not None]
    return {'chunks': len(rows), 'audio_seconds': sum(durations), 'inference_seconds': sum(row['inference_seconds'] for row in rows),
            'rtf': sum(row['inference_seconds'] for row in rows)/sum(durations),
            'first_chunk_seconds': rows[0]['inference_seconds'], 'rate_cv': pstdev(rates)/mean(rates),
            'rate_min': min(rates), 'rate_max': max(rates), 'mean_cepstral_cosine': mean(pairs) if pairs else None,
            'pitch_hz': [row['median_pitch_hz'] for row in rows]}


def run(punctuation_only=False):
    os.environ.update(HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1', HF_HUB_DISABLE_TELEMETRY='1',
                      HF_HOME=str(ROOT/'.runtime'/'huggingface'))
    import mlx.core as mx
    import numpy as np
    from mlx_audio.tts.utils import load_model
    if OUTPUT.is_symlink():
        raise RuntimeError('Unexpected A/B output symlink')
    lease = SessionLease(ROOT / '.runtime')
    try:
        destination = OUTPUT / time.strftime('run-%Y%m%d-%H%M%S')
        destination.mkdir(parents=True)
        started = time.monotonic()
        model = load_model(model_path())
        print(f'Model loaded in {time.monotonic()-started:.2f}s; config {model.generate_config}', flush=True)
        report = {'checkpoint_config': model.generate_config, 'profiles': PROFILES, 'languages': {}}
        for language, speaker in ([('chinese','vivian')] if punctuation_only else [('english','ryan'), ('chinese','vivian')]):
            parsed = parse_markdown((ROOT/'tests'/'fixtures'/f'acoustic-{language}.md').read_text())
            separate = [part for p in parsed['paragraphs'] for part in p['chunks']]
            grouped = [chunk['text'] for chunk in parsed['chunks']]
            result = {'speaker': speaker, 'separate_texts': separate, 'grouped_texts': grouped, 'samples': {}, 'summary': {}}
            report['languages'][language] = result
            audio_by_name = {}
            def synth(label, text, profile, seed):
                mx.random.seed(seed)
                start = time.monotonic()
                first = None
                pieces = []
                rate = None
                for item in model.generate_custom_voice(text=text,speaker=speaker,language=language,
                        instruct=STYLES['audiobook'],stream=True,streaming_interval=1.,**PROFILES[profile]):
                    if first is None: first = time.monotonic()-start
                    rate = item.sample_rate
                    pieces.append(np.asarray(item.audio,dtype=np.float32).reshape(-1))
                duration = time.monotonic()-start
                samples = np.concatenate(pieces)
                path = destination/f'{language}-{label}.wav'
                write_wav(path,samples,rate)
                centroid,f0 = acoustic_features(samples,rate)
                units = len(re.findall(r'[\u3400-\u9fff]',text)) if language=='chinese' else len(re.findall(r"\b[\w’'-]+\b",text))
                row = dict(file=path.name,profile=profile,seed=seed,seconds=len(samples)/rate,linguistic_units=units,
                           inference_seconds=duration,first_yield_seconds=first,median_pitch_hz=f0,cepstral_centroid=centroid)
                result['samples'][label] = row
                audio_by_name[label] = (samples,rate)
                print(language,label,f'{row["seconds"]:.2f}s audio, {duration:.2f}s inference, f0={f0}',flush=True)
                return row
            def sequence(label,texts,profile, fixed_seed=False):
                names=[]
                for index,text in enumerate(texts):
                    name=f'{label}-{index+1}'
                    synth(name,text,profile,101 if fixed_seed else 101+index)
                    names.append(name)
                waves,rates=zip(*(audio_by_name[name] for name in names))
                write_wav(destination/f'{language}-{label}-joined.wav',np.concatenate(waves),rates[0])
                result['summary'][label]=summarize([result['samples'][name] for name in names])
            if punctuation_only:
                for profile in PROFILES:
                    sequence(f'{profile}-grouped', grouped, profile, fixed_seed=True)
                (destination/'results.json').write_text(json.dumps(report,indent=2,ensure_ascii=False))
                continue
            sequence('baseline-separate', separate, 'default')
            repeated = synth('baseline-repeat',separate[1],'default',909)
            result['summary']['baseline_repeat_cosine']=similarity(result['samples']['baseline-separate-2'],repeated)
            for profile in PROFILES:
                sequence(f'{profile}-grouped',grouped,profile)
                repeated=synth(f'{profile}-repeat',grouped[0],profile,909)
                result['summary'][f'{profile}_repeat_cosine']=similarity(result['samples'][f'{profile}-grouped-1'],repeated)
            # Equal seed across different texts and exact same-input repeat isolate seed effects.
            for profile in ('moderate','low'):
                first_name=f'{profile}-grouped-1'
                same=synth(f'{profile}-fixed-repeat',grouped[0],profile,101)
                second=synth(f'{profile}-fixed-second',grouped[1],profile,101)
                result['summary'][f'{profile}-same_seed_repeat_cosine']=similarity(result['samples'][first_name],same)
                result['summary'][f'{profile}-same_seed_exact_pcm']=np.array_equal(audio_by_name[first_name][0],audio_by_name[f'{profile}-fixed-repeat'][0])
                names=[first_name,f'{profile}-fixed-second']
                result['summary'][f'{profile}-fixed-grouped']=summarize([result['samples'][name] for name in names])
                write_wav(destination/f'{language}-{profile}-fixed-grouped-joined.wav',np.concatenate([audio_by_name[name][0] for name in names]),audio_by_name[first_name][1])
            (destination/'results.json').write_text(json.dumps(report,indent=2,ensure_ascii=False))
        print(f'Completed: {destination}',flush=True)
    finally:
        lease.close()


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--clean',action='store_true',help='Remove retained A/B runs')
    parser.add_argument('--chinese-punctuation',action='store_true',help='Compare the three fixed-seed profiles on Chinese chunks only')
    args=parser.parse_args()
    clean() if args.clean else run(args.chinese_punctuation)
