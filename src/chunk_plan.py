"""Construct speech chunks across Markdown paragraphs, keeping navigation anchors."""
import re

MAX_CHUNK = 260
TARGET_UNITS = 135
MIN_UNITS = 65
MAX_UNITS = 205
CJK = re.compile(r'[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\U00020000-\U0002fa1f]')
SENTENCE_END = re.compile(r'[.!?。！？；;：:…][\s\"”’」』）)]*$')
BOUNDARIES = re.compile(r'[.!?。！？；;](?:\s+|(?=[^\x00-\x7f]))')
CLAUSE_BOUNDARIES = re.compile(r'[,，、:：；;]')


def speech_units(text):
    # In the baseline, Han characters took approximately twice the time of Latin characters.
    return len(text) + 1.5 * len(CJK.findall(text))


def split_long(text):
    """Prefer sentence breaks, then words, with a bounded CJK-safe fallback."""
    remaining = text.strip()
    while len(remaining) > MAX_CHUNK or speech_units(remaining) > TARGET_UNITS + 35:
        limit = 0
        units = 0
        for character in remaining[:MAX_CHUNK]:
            units += 2.5 if CJK.match(character) else 1
            if units > TARGET_UNITS:
                break
            limit += 1
        window = remaining[:limit]
        candidates = [match.end() for match in BOUNDARIES.finditer(window)
                      if speech_units(window[:match.end()]) >= MIN_UNITS]
        if not candidates:
            candidates = [match.end() for match in CLAUSE_BOUNDARIES.finditer(window)
                          if speech_units(window[:match.end()]) >= MIN_UNITS]
        cut = candidates[-1] if candidates else window.rfind(' ')
        if cut < limit // 3:
            cut = limit
        yield remaining[:cut].strip()
        remaining = remaining[cut:].strip()
    if remaining:
        yield remaining


def join_fragments(fragments):
    result = ''
    previous = None
    for fragment in fragments:
        text = fragment['text']
        if previous is not None:
            if previous['paragraph'] != fragment['paragraph'] and not SENTENCE_END.search(result):
                result += '。' if CJK.search(previous['text']) else '.'
            if not (CJK.match(text) and (CJK.search(result[-1:]) or result[-1:] in '。！？；，：、')):
                result += ' '
        result += text
        previous = fragment
    return result


def make_chunk(fragments):
    text = join_fragments(fragments)
    anchors = {}
    for index, fragment in enumerate(fragments):
        paragraph = fragment['paragraph']
        if paragraph not in anchors:
            suffix = join_fragments(fragments[index:])
            anchors[paragraph] = {'text': suffix, 'units': speech_units(suffix)}
    return {'text': text, 'paragraph': fragments[0]['paragraph'],
            'end_paragraph': fragments[-1]['paragraph'], 'units': speech_units(text), 'anchors': anchors}


def build_chunks(paragraphs):
    """Group adjacent short blocks and preserve boundaries for sections and long prose."""
    groups = []
    current = []
    for index, paragraph in enumerate(paragraphs):
        for part, text in enumerate(split_long(paragraph['text'])):
            fragment = {'paragraph': index, 'text': text}
            if current:
                joined = join_fragments([*current, fragment])
                current_units = speech_units(join_fragments(current))
                # A new heading normally starts its own section. Merge it forward with prose.
                section_break = part == 0 and paragraph.get('heading', False)
                short_tail = speech_units(text) < MIN_UNITS / 2 and not section_break
                forward = (part == 0 and short_tail and current_units >= MIN_UNITS
                           and index + 1 < len(paragraphs) and not paragraphs[index + 1].get('heading', False))
                fits = len(joined) <= MAX_CHUNK and speech_units(joined) <= MAX_UNITS
                balanced = speech_units(joined) <= TARGET_UNITS or current_units < MIN_UNITS or short_tail
                if not fits or not balanced or forward or (section_break and current_units >= MIN_UNITS):
                    groups.append(current)
                    current = []
            current.append(fragment)
    if current:
        groups.append(current)
    # A final isolated short block can join backward when the hard budget permits.
    if len(groups) > 1 and speech_units(join_fragments(groups[-1])) < MIN_UNITS:
        merged = [*groups[-2], *groups[-1]]
        joined = join_fragments(merged)
        if len(joined) <= MAX_CHUNK and (speech_units(joined) <= TARGET_UNITS
                                         or speech_units(join_fragments(groups[-1])) < MIN_UNITS / 2
                                         and speech_units(joined) <= MAX_UNITS):
            groups[-2:] = [merged]
    return [make_chunk(group) for group in groups]
