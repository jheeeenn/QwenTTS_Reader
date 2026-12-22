#!/usr/bin/env python3
"""Optional offline ASR validation of the retained references and A/B/C recordings."""
import argparse
import json
import os
from pathlib import Path

from section_transcribe import ROOT, SessionLease, tokens, edit_counts, parse_markdown
from reference_conditioning import TRANSCRIPTS


def run(model_path, folder):
    os.environ.update(HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1', HF_HUB_DISABLE_TELEMETRY='1')
    from mlx_audio.stt import load
    lease = SessionLease(ROOT / '.runtime')
    try:
        model = load(Path(model_path).resolve(), strict=True)
        results = {}
        def compare(key, expected, audio, language):
            transcript = model.generate(str(audio), language='en' if language == 'English' else 'zh',
                                        task='transcribe', temperature=0., verbose=False).text.strip()
            ref, hyp = tokens(expected, language.lower()), tokens(transcript, language.lower())
            sub, delete, insert = edit_counts(ref, hyp)
            results[key] = dict(transcript=transcript, reference_units=len(ref), substitutions=sub,
                                deletions=delete, insertions=insert, error_rate=(sub+delete+insert)/len(ref))
            (folder/'text-completeness.json').write_text(json.dumps(results, ensure_ascii=False, indent=2))
            print(key, len(ref), sub, delete, insert, flush=True)
        for language, transcript in TRANSCRIPTS.items():
            compare(language+'-reference', transcript, folder/f'{language}-reference.wav', language)
            for length in ('short','long'):
                doc = parse_markdown((ROOT/'tests'/'fixtures'/f'reference-{language.lower()}-{length}.md').read_text())
                for label in 'ABC':
                    for i, section in enumerate(doc['sections'], 1):
                        name = f'{language}-{length}-{label}-{i}'
                        compare(name, section['text'], folder/f'{name}.wav', language)
    finally:
        lease.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('model', type=Path)
    parser.add_argument('run', type=Path)
    args = parser.parse_args()
    run(args.model, args.run)
