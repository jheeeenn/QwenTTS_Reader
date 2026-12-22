import json
import os
from pathlib import Path

ROOT = Path(os.environ.get('QWEN_READER_ROOT', Path(__file__).resolve().parent.parent)).expanduser().resolve()
RUNTIME = ROOT / '.runtime'
DEFAULT_MODEL = '~/.lmstudio/models/mlx-community/Qwen3-TTS-12Hz-1.7B-CustomVoice-8bit'
DEFAULT_BASE_MODEL = '~/.lmstudio/models/mlx-community/Qwen3-TTS-12Hz-1.7B-Base-8bit'
SPEAKERS = {
    'vivian': 'Vivian · Bright, youthful Chinese voice',
    'serena': 'Serena · Warm, gentle Chinese voice',
    'uncle_fu': 'Uncle Fu · Mature, low Chinese voice',
    'dylan': 'Dylan · Clear Beijing Mandarin voice',
    'eric': 'Eric · Lively Sichuan Mandarin voice',
    'ryan': 'Ryan · Dynamic English voice',
    'aiden': 'Aiden · Sunny American English voice',
    'ono_anna': 'Ono Anna · Playful Japanese voice',
    'sohee': 'Sohee · Warm Korean voice',
}
LANGUAGES = ['Auto', 'Chinese', 'English', 'Japanese', 'Korean', 'German', 'French', 'Russian', 'Portuguese', 'Spanish', 'Italian']
STYLES = {
    'audiobook': 'Read naturally with clear articulation, expressive but restrained narration, and comfortable pauses.',
    'academic': 'Speak precisely and evenly, with a measured pace and clear emphasis on important terms.',
    'conversational': 'Speak in a relaxed, friendly conversational tone with natural rhythm.',
    'calm': 'Speak gently and calmly, with a steady pace and soft, reassuring delivery.',
    'custom': '',
}
DEFAULTS = {'speaker': 'ryan', 'language': 'English', 'style': 'audiobook', 'instruct': STYLES['audiobook'], 'speed': 1.0, 'synthesis_mode': 'icl'}


def model_path():
    config = ROOT / 'config.local.json'
    configured = json.loads(config.read_text()).get('model_path', DEFAULT_MODEL) if config.exists() else DEFAULT_MODEL
    return Path(os.environ.get('QWEN_TTS_MODEL', configured)).expanduser().resolve()


def base_model_path():
    config = ROOT / 'config.local.json'
    configured = json.loads(config.read_text()).get('base_model_path', DEFAULT_BASE_MODEL) if config.exists() else DEFAULT_BASE_MODEL
    return Path(os.environ.get('QWEN_TTS_BASE_MODEL', configured)).expanduser().resolve()


def validate_preferences(values):
    result = dict(DEFAULTS)
    for key in ('speaker', 'language', 'style'):
        permitted = {'speaker': SPEAKERS, 'language': LANGUAGES, 'style': STYLES}[key]
        if values.get(key) in permitted:
            result[key] = values[key]
    if values.get('synthesis_mode') in ('custom', 'embedding', 'icl'):
        result['synthesis_mode'] = values['synthesis_mode']
    if isinstance(values.get('instruct'), str):
        result['instruct'] = values['instruct'][:2000]
    try:
        result['speed'] = max(0.5, min(2.0, float(values.get('speed', 1))))
    except (TypeError, ValueError):
        pass
    return result


def load_preferences():
    try:
        values = json.loads((RUNTIME / 'preferences.json').read_text())
        # Preferences saved before synthesis modes existed used CustomVoice.
        values.setdefault('synthesis_mode', 'custom')
        return validate_preferences(values)
    except (OSError, ValueError, TypeError, AttributeError):
        return dict(DEFAULTS)


def save_preferences(values):
    RUNTIME.mkdir(parents=True, exist_ok=True)
    path = RUNTIME / 'preferences.json'
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(validate_preferences(values), indent=2), encoding='utf-8')
    temp.replace(path)
