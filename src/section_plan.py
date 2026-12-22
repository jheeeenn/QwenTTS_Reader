"""Plan continuous inference sections separately from playback packets."""
from chunk_plan import join_fragments, make_chunk, speech_units, split_long

# Approximately 4–5 prior speech chunks. Actual codec output is measured in the
# section benchmark, and the worker separately checks the checkpoint token budget.
MAX_SECTION_UNITS = 650


def build_sections(paragraphs):
    sections = []
    fragments = []
    for index, paragraph in enumerate(paragraphs):
        major_heading = paragraph.get('heading_level', 0) in (1, 2)
        if major_heading and fragments and any(not paragraphs[f['paragraph']].get('heading') for f in fragments):
            sections.append(make_chunk(fragments))
            fragments = []
        for text in split_long(paragraph['text']):
            fragment = {'paragraph': index, 'text': text}
            joined = join_fragments([*fragments, fragment])
            if fragments and speech_units(joined) > MAX_SECTION_UNITS:
                sections.append(make_chunk(fragments))
                fragments = []
            fragments.append(fragment)
    if fragments:
        sections.append(make_chunk(fragments))
    return sections
