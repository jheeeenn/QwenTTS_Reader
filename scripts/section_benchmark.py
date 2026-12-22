#!/usr/bin/env python3
"""Measure the previous chunks and true single-context streaming sections locally."""
import argparse
import json
import os
import re
import shutil
import sys
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'src'))
from audio_cache import SessionLease
from generation_profile import generate_audio
from markdown_doc import parse_markdown
from settings import STYLES, model_path

OUTPUT = ROOT / '.runtime' / 'section-ab'


def write_wav(path, samples, rate):
    with wave.open(str(path), 'wb') as wav:
        wav.setparams((1, 2, rate, 0, 'NONE', 'not compressed'))
        wav.writeframes(samples)


def clean():
    if OUTPUT.is_symlink():
        raise RuntimeError('Unexpected section A/B directory')
    if OUTPUT.exists():
        lease = SessionLease(ROOT / '.runtime')
        try:
            for path in OUTPUT.iterdir():
                if path.is_dir() and not path.is_symlink() and re.fullmatch(r'run-\d{8}-\d{6}', path.name):
                    shutil.rmtree(path)
        finally:
            lease.close()


def run():
    os.environ.update(HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1', HF_HUB_DISABLE_TELEMETRY='1', HF_HOME=str(ROOT/'.runtime'/'huggingface'))
    import mlx.core as mx
    import numpy as np
    from mlx_audio.tts.utils import load_model
    if OUTPUT.is_symlink():
        raise RuntimeError('Unexpected section A/B directory')
    lease = SessionLease(ROOT / '.runtime')
    try:
        folder = OUTPUT / time.strftime('run-%Y%m%d-%H%M%S')
        folder.mkdir(parents=True)
        print('A/B output:', folder, flush=True)
        started = time.monotonic()
        model = load_model(model_path())
        config = model.generate_config or {}
        ctx = model.config.talker_config.max_position_embeddings
        max_tokens = config.get('max_new_tokens', 2048)
        print('Model ready', round(time.monotonic()-started,3), 'context', ctx, 'max_new_tokens', max_tokens, flush=True)
        report = {'context': ctx, 'max_new_tokens': max_tokens, 'sample_rate': model.sample_rate, 'cases': {}}
        for language, speaker in [('english','ryan'), ('chinese','vivian')]:
            doc = parse_markdown((ROOT/'tests'/'fixtures'/f'section-{language}.md').read_text())
            source = ''.join(char.lower() for paragraph in doc['paragraphs'] for char in paragraph['text'] if char.isalnum())
            planned = ''.join(char.lower() for section in doc['sections'] for char in section['text'] if char.isalnum())
            assert planned == source, 'Section planner lost or duplicated source text'
            report['cases'][language] = {'input_lexical_characters': len(source), 'section_input_coverage_percent': 100}
            for label, units in [('independent',doc['chunks']), ('continuous',doc['sections'])]:
                recordings = []
                requests = []
                rate = 24000
                for index, unit in enumerate(units):
                    text = unit['text']
                    mx.reset_peak_memory()
                    begin = time.monotonic()
                    pcm = []
                    first_yield = None
                    output_tokens = 0
                    packet_times = []
                    for result in generate_audio(model,mx,text,speaker,language,STYLES['audiobook']):
                        now = time.monotonic()-begin
                        if first_yield is None:
                            first_yield = now
                        rate = result.sample_rate
                        packet = (np.clip(np.asarray(result.audio).reshape(-1),-1,1)*32767).astype('<i2').tobytes()
                        pcm.append(packet)
                        output_tokens += result.token_count
                        packet_times.append({'at_seconds':round(now,4),'frames':len(packet)//2})
                    audio = b''.join(pcm)
                    seconds = len(audio)/2/rate
                    elapsed = time.monotonic()-begin
                    datum = {'units':unit['units'],'text_tokens':len(model.tokenizer.encode(text)),
                             'output_codec_tokens':output_tokens,'packets':len(pcm),'audio_seconds':seconds,
                             'first_yield_seconds':first_yield,'inference_seconds':elapsed,'rtf':elapsed/seconds,
                             'peak_bytes':mx.get_peak_memory(),'active_bytes':mx.get_active_memory(),
                             'ended_below_limit':output_tokens < max_tokens,'packet_times':packet_times}
                    requests.append(datum)
                    recordings.append(audio)
                    write_wav(folder/f'{language}-{label}-{index+1}.wav',audio,rate)
                    print(language,label,index+1,'audio',round(seconds,2),'inference',round(elapsed,2),
                          'tokens',output_tokens,'peak',round(datum['peak_bytes']/1e9,2),flush=True)
                joined=b''.join(recordings)
                write_wav(folder/f'{language}-{label}-joined.wav',joined,rate)
                # Retain endings separately for confirming the final sentence by ear.
                write_wav(folder/f'{language}-{label}-tail.wav',joined[-12*rate*2:],rate)
                report['cases'][language][label]={'requests':requests,'total_audio_seconds':len(joined)/2/rate,
                    'total_inference_seconds':sum(r['inference_seconds'] for r in requests),
                    'first_audio_yield_seconds':requests[0]['first_yield_seconds'],
                    'max_peak_bytes':max(r['peak_bytes'] for r in requests),
                    'all_ended_below_limit':all(r['ended_below_limit'] for r in requests)}
                (folder/'results.json').write_text(json.dumps(report,indent=2))
        print('Finished:',folder,flush=True)
    finally:
        lease.close()


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--clean',action='store_true',help='Remove retained comparison recordings')
    args=parser.parse_args()
    clean() if args.clean else run()
