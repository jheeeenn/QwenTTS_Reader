# QwenTTS Reader

An offline macOS Markdown reader for Apple Silicon. Python runs Qwen3-TTS through MLX Audio in a dedicated process, and the local interface uses PyWebView and WebKit.

## Install and build

Requires a compatible Python 3.11 environment, Apple Silicon macOS, Xcode Command Line Tools, and a locally downloaded Qwen3-TTS CustomVoice model containing its speech tokenizer.

The default environment is `~/qwen-tts-env` with `mlx-audio==0.6.12`, `mlx==0.33.0` and `markdown-it-py==4.4.0`. The default model is `~/.lmstudio/models/mlx-community/Qwen3-TTS-12Hz-1.7B-CustomVoice-8bit`.

```sh
./scripts/build.sh
open 'dist/QwenTTS Reader.app'
```

The build only installs the GUI dependencies in `.runtime/vendor` when needed. It uses the existing Python and model, and assembles and ad-hoc signs a native `.app` bundle. No network is used by the running reader. Keep the bundle in `dist/` inside the project so it can resolve its dependencies and runtime folder.

For another compatible environment, run `QWEN_TTS_PYTHON=/path/to/python3.11 ./scripts/build.sh`. If preparing a new environment, install the pinned packages in `requirements.txt` first. To use a different local CustomVoice model, create `config.local.json` in the project root containing `{"model_path":"/absolute/path/to/model"}`, or supply `QWEN_TTS_MODEL` when launching directly. The build is portable across installations with compatible Python 3.11 frameworks and must be rebuilt after moving the Python installation.

## Use

Open or drop a Markdown document, choose any of the nine speakers, select language and speaking style, and edit the natural-language voice instruction. Press Play as soon as the model is ready. The reader groups adjacent short paragraphs and headings into bounded speech chunks, preferring sentence or clause boundaries. It begins playback after the first generated chunk, then estimates how many seconds of audio are available at the selected playback speed and schedules serialized prefetches. The timeline seeks within the current audio chunk. Paragraph highlighting covers the source range when several paragraphs share one waveform. Click a paragraph or use previous/next to start from its exact text, including when it is inside a combined chunk. Export audio generates any missing chunks and opens a save dialog for a complete WAV file.

The preview excludes active HTML and external resource loading. Code fences are rendered but skipped in speech, and Markdown links are read by their labels. Preferences live in `.runtime/preferences.json` and are preserved. Generated clips are temporary and scoped to the currently open document under `.runtime/audio/session-…/document-…/`. Playback, prefetch, replay, seeking and export reuse those clips during the document's lifetime. Loading a different document cancels previous jobs, waits for the worker to stop writing, then removes the previous document's audio. Startup recovers abandoned sessions and legacy cached WAVs and partial files. The app and worker share a session lock, so a new session cannot clean up while an earlier worker is still alive. Only WAVs saved explicitly through Export audio are persistent. Choose an export folder outside the temporary cache and model directories.

## Acoustic consistency

The pinned MLX Audio 0.6.12 CustomVoice implementation uses the checkpoint's speaker token, language token and optional instruction for every independent request. Its checkpoint defaults are temperature 0.9, top-k 50, top-p 1.0, repetition penalty 1.05 and 8192 maximum tokens. The implementation resets autoregressive and streaming-decoder state for each request. Both the main and residual codebooks use the sampling parameters. The CustomVoice method has no native rate parameter or previous-audio conditioning interface. Its model instance has no trained speaker encoder for reference-audio cloning or speaker verification. The playback speed setting remains the existing WebKit playback-rate control.

The selected profile uses temperature **0.65**, top-k **40**, top-p **0.95**, repetition penalty **1.05**, and MLX random seed **101** reset before each serialized inference. The checkpoint token limit remains in effect. This profile was selected after comparing default, moderate and low (0.35/20/0.90) sampling, independently generated paragraphs, combined passages, repeated inputs with different seeds and fixed-seed repeats. Fixed-seed repeats were sample-identical in the controlled English and Chinese tests. Identical seeds cannot ensure identical vocal delivery across different text.

A bounded planner uses an approximate speech-length budget (CJK characters count as 2.5 units), combines short headings/sentences with neighboring prose, preserves section and sentence boundaries where feasible, and inserts natural heading punctuation. Chinese sentence punctuation is kept without added Latin whitespace. Generated audio retains its native sample timing, and synthesis uses the existing single model. The prefetch controller learns approximate audio duration per text unit and synthesis RTF from completed jobs, then targets an 8–22 second playback-time buffer, adjusted for the selected speed, with at most three completed/in-flight lookahead chunks and one serialized synthesis. It schedules the first lookahead only once WebKit actually begins playing.

### Controlled benchmark (Ryan English, Vivian Chinese, audiobook instruction)

The same lexical passages from `tests/fixtures/acoustic-english.md` and `tests/fixtures/acoustic-chinese.md` were generated with checkpoint-default independent paragraph sampling and the selected profile's grouped chunks. A follow-up Chinese test compared profiles with natural punctuation and no inserted inter-sentence Latin spaces. Rate CV is the population coefficient of variation of words/second (English) or Han characters/second (Chinese) across generated chunks. Cepstral cosine is mean pairwise cosine of speech-active MFCC centroids computed with the existing NumPy/SciPy environment; it is a coarse spectral similarity proxy affected by phonetic content and chunk length.

| Metric | English baseline | English selected | Chinese baseline | Chinese selected |
|---|---:|---:|---:|---:|
| Generated chunks | 4 | 2 | 4 | 2 |
| Audio duration (s) | 15.28 | 14.32 | 19.52 | 22.96 |
| Inference RTF | 0.488 | 0.499 | 0.453 | 0.448 |
| Rate CV | 0.245 | 0.035 | 0.311 | 0.026 |
| Cepstral cosine | 0.936 | 0.984 | 0.627 | 0.954 |

These results favor moderate fixed-seed sampling with context-aware grouping for the two test passages. The fixed seed makes the tested same inputs repeatable. Acoustic conditioning across independent calls is unavailable through this checkpoint's CustomVoice interface. Speaker-verification and perceptual pronunciation/naturalness require separate evaluation.

A separate native WebKit playback run used the previous application and the rebuilt implementation, the identical passages, speakers, instructions and 1× playback. It measured `playing` events and natural transitions in the performance log:

| Metric | English baseline | English selected | Chinese baseline | Chinese selected |
|---|---:|---:|---:|---:|
| TTFA (s) | 1.144 | 3.711 | 0.832 | 6.104 |
| Longest inter-chunk gap (ms) | 1965 | 81 | 3670 | 79 |
| Generated audio (s) | 14.88 | 14.32 | 22.64 | 22.96 |
| Native inference RTF | 0.476 | 0.468 | 0.448 | 0.442 |

The combined first chunks increase TTFA because the reader plays a completed WAV chunk. Both selected native exports were byte-identical to the corresponding controlled A/B joined samples. A five-chunk playback test verified additional lookahead when a ready chunk and remaining playback totaled 7.76 seconds against the 8-second buffer target. Closing during the resulting prefetch terminated the worker and cleared the temporary audio.

To reproduce the experiment, close the reader and run:

```sh
~/qwen-tts-env/bin/python scripts/acoustic_benchmark.py
~/qwen-tts-env/bin/python scripts/acoustic_benchmark.py --chinese-punctuation
```

WAVs (individual chunks, joined baseline and candidate passages, same-input repeats) and JSON metrics remain in `.runtime/acoustic-ab/run-*` for manual comparison. They are isolated from the normal temporary playback pool, excluded from Git, and remain available after the reader quits. Remove retained runs explicitly when finished listening, with the reader closed:

```sh
~/qwen-tts-env/bin/python scripts/acoustic_benchmark.py --clean
```

## Shutdown

Close the window or choose Quit (Command+Q). The app stops its dedicated inference process, including during synthesis, with a bounded forced-termination fallback. After confirming the worker has exited, the app removes its temporary audio directory. The model remains loaded for the session. The application uses an in-process JavaScript bridge and has no listening HTTP server, login item or background service.

## Performance tracing

The app appends JSON Lines to `.runtime/performance.log`. Each record has a UTC timestamp, a monotonic timestamp and a unique session ID. Document, playback run, job and chunk IDs correlate UI events and worker activity. The active trace and four rotated files are limited to 1 MB each (5 MB total). These files are excluded from Git and survive normal quit and relaunch. No document text, filenames, voice instructions or audio payloads are recorded in the performance trace.

The trace includes startup and model readiness, Markdown parsing and canonical/original chunk counts, job queue/dispatch, first synthesis yield, inference and generated audio duration, RTF, MLX active/peak/cache bytes where available, prefetch, cache hits, audio transfer, decoding, playback, buffering, cancellation, export, worker termination and cleanup. It also records speaker/language selections, a session-scoped instruction digest for correlation, sampling profile and seed, estimated/available playback buffer durations and adaptive prefetch decisions. A normal shutdown writes `session_summary` with event counts, timing aggregates and weighted RTF (total completed inference time divided by generated audio duration).

- `startup_ms` starts at Python application entry. `ui_ready` marks the bridge/UI becoming available and `model_ready` marks loaded weights and tokenizer.
- `queue_ms` in `inference_start` is measured from backend enqueue to worker inference start. `first_yield_ms` is the time until the first MLX streaming yield; the current playback behavior still waits for its complete manageable chunk.
- `ttfa_ms` measures the WebKit play request to the actual media `playing` event, including backend queue, synthesis, polling, transfer and decoding. Cached replay and resume are distinguishable by the `cache_hit` flag and `reason`.
- `transfer_ms` is the successful audio-poll bridge round trip, including delivery of encoded audio. `audio_transfer_prepare` records server-side WAV read/encoding and completion-to-poll delay separately. `decode_ms` records the browser's blob preparation.
- `buffer_ms` is the gap between the previous chunk's `ended` event and the next chunk's `playing` event. Python/worker durations use `time.monotonic_ns()` and browser durations use `performance.now()` in its own clock domain. Frontend records also carry client wall time for correlation. Native shutdown may interrupt WebKit before a final event reaches the bridge; those records identify backend-observed durations separately.

View the latest events with `tail -n 20 .runtime/performance.log`. RTF below 1 means faster synthesis than the length of the generated audio; playback speed and individual inter-chunk gaps are recorded separately.

## Restore from GitHub

Clone this repository, then run `./scripts/build.sh`. Rebuilding will restore the GUI dependencies and application bundle. The existing model and Python environment live outside the checkout. For an alternate machine, configure the local environment/model paths before building. Personal preferences, trace logs and temporary audio are local to each checkout. Explicitly exported WAVs remain at their chosen destinations.

```sh
PYTHONPATH=src PYTHONDONTWRITEBYTECODE=1 ~/qwen-tts-env/bin/python -m unittest discover -s tests -v
```

Upstream [Qwen3-TTS](https://github.com/QwenLM/Qwen3-TTS) and [MLX Audio](https://github.com/Blaizzy/mlx-audio).
