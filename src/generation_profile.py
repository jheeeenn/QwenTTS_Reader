"""Acoustic profile selected by the local English/Chinese controlled A/B."""

PROFILE_NAME = 'consistent-v1'
SEED = 101
# Supported CustomVoice options only. Keep the checkpoint's token limit and decoder mode.
SAMPLING = {'temperature': 0.65, 'top_k': 40, 'top_p': 0.95, 'repetition_penalty': 1.05}


def generate_audio(model, mx, text, speaker, language, instruct, seed=SEED):
    # The dedicated serialized worker owns the RNG. Reset it immediately before
    # each independent request so retries and new sessions reproduce the same draw.
    mx.random.seed(seed)
    return model.generate_custom_voice(text=text, speaker=speaker, language=language.lower(),
                                       instruct=instruct or None, verbose=False, stream=True,
                                       streaming_interval=1.0, **SAMPLING)
