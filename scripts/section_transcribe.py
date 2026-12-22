"""Optional offline validation of synthetic section recordings with an installed local Whisper model."""
import argparse
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'src'))
sys.path.insert(0, str(ROOT / '.runtime' / 'vendor'))
from audio_cache import SessionLease
from markdown_doc import parse_markdown


def tokens(text, language):
    if language == 'english':
        return re.findall(r"[a-z0-9]+(?:'[a-z]+)?", text.lower())
    # The recognizer may use traditional script for identical Mandarin speech.
    from Foundation import NSString
    simplified = str(NSString.stringWithString_(text).stringByApplyingTransform_reverse_('Traditional-Simplified', False))
    return [character.lower() for character in simplified if character.isalnum()]


def edit_counts(reference, hypothesis):
    # (substitutions, deletions, insertions), minimum edit-distance alignment.
    row = [(0, 0, j) for j in range(len(hypothesis) + 1)]
    for i, expected in enumerate(reference, 1):
        updated = [(0, i, 0)]
        for j, actual in enumerate(hypothesis, 1):
            sub = row[j - 1]
            diagonal = (sub[0] + (expected != actual), sub[1], sub[2])
            delete = (row[j][0], row[j][1] + 1, row[j][2])
            insert = (updated[-1][0], updated[-1][1], updated[-1][2] + 1)
            updated.append(min((diagonal, delete, insert), key=sum))
        row = updated
    return row[-1]


def run(model_path, folder):
    os.environ.update(HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1', HF_HUB_DISABLE_TELEMETRY='1')
    from mlx_audio.stt import load
    lease = SessionLease(ROOT / '.runtime')
    try:
        model = load(Path(model_path).resolve(), strict=True)
        report = {'model': 'multilingual Whisper-small 4-bit', 'chinese_normalization': 'Traditional-Simplified (Foundation)', 'cases': {}}
        for language, code in [('english', 'en'), ('chinese', 'zh')]:
            doc = parse_markdown((ROOT/'tests'/'fixtures'/f'section-{language}.md').read_text())
            reference_text = ' '.join(p['text'] for p in doc['paragraphs'])
            reference = tokens(reference_text, language)
            report['cases'][language] = {}
            markers = ['thefinalmarkerisasilverlantern'] if language == 'english' else ['最后的标记是一盏银色灯笼', '最後的標記是一盞銀色燈籠']
            for version in ('independent', 'continuous'):
                output = model.generate(str(folder/f'{language}-{version}-joined.wav'), language=code,
                                        task='transcribe', temperature=0.0, verbose=False)
                transcript = output.text.strip()
                hypothesis = tokens(transcript, language)
                substitutions, deletions, insertions = edit_counts(reference, hypothesis)
                normalized = ''.join(hypothesis)
                result = {'transcript': transcript, 'reference_units': len(reference), 'recognized_units': len(hypothesis),
                          'substitutions': substitutions, 'deletions': deletions, 'insertions': insertions,
                          'error_rate': (substitutions+deletions+insertions)/len(reference),
                          'matched_reference_percent': 100*(len(reference)-substitutions-deletions)/len(reference),
                          'end_marker_recognized': any(marker in normalized for marker in markers)}
                report['cases'][language][version] = result
                print(language,version,json.dumps(result,ensure_ascii=False),flush=True)
                (folder/'text-completeness.json').write_text(json.dumps(report,ensure_ascii=False,indent=2))
    finally:
        lease.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('model',type=Path,help='Existing local Whisper checkpoint with its tokenizer and processor')
    parser.add_argument('run', type=Path, help='Section A/B run directory')
    args = parser.parse_args()
    run(args.model,args.run)
