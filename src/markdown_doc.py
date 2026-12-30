import re
from html import escape

from markdown_it import MarkdownIt

from chunk_plan import MAX_CHUNK, build_chunks
from section_plan import build_sections

URL = re.compile(r'(?:https?://|ftp://|www\.)[^\s<>]+|\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}', re.IGNORECASE)


def chunk_text(text):
    """Prefer sentence boundaries, then whitespace, then a hard Unicode limit."""
    remaining = text.strip()
    chunks = []
    while len(remaining) > MAX_CHUNK:
        window = remaining[:MAX_CHUNK + 1]
        sentences = list(re.finditer(r'[.!?。！？；;](?:\s+|(?=[^\x00-\x7f]))', window))
        split = sentences[-1].end() if sentences and sentences[-1].end() >= MAX_CHUNK // 3 else -1
        if split < 0:
            split = max(window.rfind(' '), window.rfind('\n'))
        if split <= 0:
            split = MAX_CHUNK
        chunks.append(remaining[:split].strip())
        remaining = remaining[split:].strip()
    if remaining:
        chunks.append(remaining)
    return chunks


def spoken_inline(token):
    parts = []
    for child in token.children or []:
        if child.type in {'text', 'code_inline', 'image'}:
            parts.append(child.content)
        elif child.type in {'softbreak', 'hardbreak'}:
            parts.append(' ')
    return ' '.join(URL.sub('', ''.join(parts)).split())


def parse_markdown(source, *, preview=False):
    parser = MarkdownIt('commonmark', {'html': False, 'linkify': False}).enable('table').enable('strikethrough')
    # Render links as labels and images as alt text. No supplied URL reaches the DOM.
    parser.renderer.rules['link_open'] = lambda *args: '<span class="document-link">'
    parser.renderer.rules['link_close'] = lambda *args: '</span>'
    parser.renderer.rules['image'] = lambda tokens, idx, *_: '<span class="image-alt">' + escape(tokens[idx].content) + '</span>'
    tokens = parser.parse(source)
    paragraphs = []
    count = 0
    for index, token in enumerate(tokens):
        if token.type != 'inline' or index == 0:
            continue
        text = spoken_inline(token)
        if not text:
            continue
        parent = tokens[index - 1]
        if parent.type not in {'paragraph_open', 'heading_open', 'th_open', 'td_open'}:
            continue
        parent.hidden = False
        if index + 1 < len(tokens):
            tokens[index + 1].hidden = False
        parent.attrSet('data-paragraph', str(count))
        count += 1
        if preview:
            continue
        paragraphs.append({'text': text, 'chunks': chunk_text(text), 'heading': parent.type == 'heading_open',
                           'heading_level': int(parent.tag[1:]) if parent.type == 'heading_open' else 0})
    html = parser.renderer.render(tokens, parser.options, {})
    if preview:
        return {'html': html, 'count': count}
    return {'html': html, 'paragraphs': paragraphs, 'chunks': build_chunks(paragraphs), 'sections': build_sections(paragraphs)}
