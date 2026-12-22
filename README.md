# QwenTTS Reader

An offline macOS Markdown reader for Apple Silicon. Python runs Qwen3-TTS through MLX Audio in a dedicated process, and the local interface uses PyWebView and WebKit.

## Install and build

Requires a compatible Python 3.11 environment, Apple Silicon macOS, Xcode Command Line Tools, and a locally downloaded Qwen3-TTS CustomVoice model containing its speech tokenizer.

The default environment is `~/qwen-tts-env` with `mlx-audio==0.6.12`, `mlx==0.33.0` and `markdown-it-py==4.4.0`. The default model is `~/.lmstudio/models/mlx-community/Qwen3-TTS-12Hz-1.7B-CustomVoice-8bit`.

```sh
./scripts/build.sh
open 'dist/QwenTTS Reader.app'
```

The build only installs the GUI dependencies in `.runtime/vendor` when needed. It uses the existing Python and model, compiles a small native AVFoundation playback helper, and assembles and ad-hoc signs a native `.app` bundle. No network is used by the running reader. Keep the bundle in `dist/` inside the project so it can resolve its dependencies and runtime folder.

For another compatible environment, run `QWEN_TTS_PYTHON=/path/to/python3.11 ./scripts/build.sh`. If preparing a new environment, install the pinned packages in `requirements.txt` first. To use a different local CustomVoice model, create `config.local.json` in the project root containing `{"model_path":"/absolute/path/to/model"}`, or supply `QWEN_TTS_MODEL` when launching directly. The build is portable across Apple Silicon macOS installations with compatible Python 3.11 frameworks and must be rebuilt after moving the Python installation.

### Optional Base checkpoint

CustomVoice remains the default and works without a reference or Base checkpoint. For the two reference-conditioned modes, download the Base checkpoint and its bundled speech tokenizer to the external model directory:

```sh
~/qwen-tts-env/bin/hf download mlx-community/Qwen3-TTS-12Hz-1.7B-Base-8bit \
  --local-dir ~/.lmstudio/models/mlx-community/Qwen3-TTS-12Hz-1.7B-Base-8bit
```

The downloaded snapshot occupies approximately 2.9 GiB (2.3 GiB for model weights and 651 MiB for the speech tokenizer). Set `base_model_path` in `config.local.json` or `QWEN_TTS_BASE_MODEL` for a different local path. No automatic downloads are performed at runtime. A single worker releases the previous model, collects Python objects, and clears the MLX allocator cache before loading the requested checkpoint. The app switches lazily on the next synthesis job; reference generation switches back to CustomVoice.

## Use

Open or drop a Markdown document, choose any of the nine speakers, select language and speaking style, and edit the natural-language voice instruction. Press Play as soon as the model is ready. The reader builds bounded continuous reading sections around major headings and sentence or clause boundaries. It plays incremental PCM packets while synthesis continues, with a speed-adjusted initial buffer and adaptive prefetch of the next section. The timeline shows the generated portion of the current section (a `+` marks a growing duration). Seek anywhere within that available audio, including while synthesis is active. The highlighted paragraph range identifies the current section because the checkpoint provides audio frames without word timestamps. Click a paragraph or use previous/next to read from its exact text; an interior navigation request starts a fresh context for that section suffix. Export audio generates missing canonical sections and opens a save dialog for a complete WAV file.

The preview excludes active HTML and external resource loading. Code fences are rendered but skipped in speech, and Markdown links are read by their labels. Preferences live in `.runtime/preferences.json` and are preserved. Generated clips are temporary and scoped to the currently open document under `.runtime/audio/session-…/document-…/`. Playback, prefetch, replay, seeking and export reuse those clips during the document's lifetime. Loading a different document cancels previous jobs, waits for the worker to stop writing, then removes the previous document's audio. Startup recovers abandoned sessions and legacy cached WAVs and partial files. The app and worker share a session lock, so a new session cannot clean up while an earlier worker is still alive. Only WAVs saved explicitly through Export audio are persistent. Choose an export folder outside the temporary cache and model directories.

## Acoustic consistency

The pinned MLX Audio 0.6.12 CustomVoice implementation uses the checkpoint's speaker token, language token and optional instruction for every independent request. Its checkpoint defaults are temperature 0.9, top-k 50, top-p 1.0, repetition penalty 1.05 and 8192 maximum tokens. The implementation resets autoregressive and streaming-decoder state for each request. Both the main and residual codebooks use the sampling parameters. The CustomVoice method has no native rate parameter or previous-audio conditioning interface. Its model instance has no trained speaker encoder for reference-audio cloning or speaker verification. Playback speed is implemented by AVAudioUnitTimePitch with pitch set to zero.

The selected profile uses temperature **0.65**, top-k **40**, top-p **0.95**, repetition penalty **1.05**, and MLX random seed **101** reset before each serialized inference. The checkpoint token limit remains in effect. This profile was selected after comparing default, moderate and low (0.35/20/0.90) sampling, independently generated paragraphs, combined passages, repeated inputs with different seeds and fixed-seed repeats. Fixed-seed repeats were sample-identical in the controlled English and Chinese tests. Identical seeds cannot ensure identical vocal delivery across different text.

### Section-level continuous synthesis

A bounded planner uses an approximate speech-length budget (CJK characters count as 2.5 units), combines short headings/sentences with neighboring prose, preserves major headings and sentence or clause boundaries, and inserts natural heading punctuation. Chinese sentence punctuation is kept without added Latin whitespace. Each section is capped at **650 weighted text units**. The worker checks the tokenized text and instruction against the loaded talker's advertised context budget, retains the checkpoint's generation limit and surfaces an error if synthesis reaches that limit. The tested checkpoint advertises 32,768 talker positions and 8,192 maximum codec steps (approximately 655 seconds at 12.5 Hz). At the near-limit test lengths 643 and 629 units, one generation produced 695 and 1,005 codec steps, and peak MLX active allocation was 4.23 and 4.26 GB. These measurements support the conservative section cap on this Mac and checkpoint.

One `generate_custom_voice(stream=True, streaming_interval=1.0)` call per section owns its autoregressive talker cache and streaming speech decoder until termination. Each decoder yield is both appended to the temporary section WAV and sent as a numbered PCM packet through the existing worker pipe. The application keeps a seekable section buffer and schedules contiguous native AVAudioPlayerNode buffers in AVAudioEngine; AVAudioUnitTimePitch implements playback speed with pitch preservation. Playback starts after roughly 0.9 source seconds per 1× speed (or a completed short section). Actual device-render progress drives the playhead and first-audio trace. Buffer starvation causes an exact-frame resumption after a larger refill, with measured underruns. When the active section is complete and the remaining playback approaches a learned 6–20 second target, the app prefetches one next section using the single serialized inference worker. There is one inference context per section; audio packet boundaries do not reset the context. Explicit paragraph navigation, voice changes, cancellation and required section boundaries create independent requests. Seek and pause within generated audio operate on the existing section buffer.

The `generate_custom_voice` interface accepts a fixed text input and does not support appending new text to an existing generation session. Context persistence across arbitrary sections and reference-audio conditioning are unavailable in this CustomVoice checkpoint. There is no native word-to-frame alignment, so seek covers the generated audio and exact paragraph navigation synthesizes the remaining text from that paragraph. Audio-device render timing is a practical TTFA measurement; physical speaker latency is outside this measurement.

### Previous acoustic-profile benchmark (Ryan English, Vivian Chinese, audiobook instruction)

The same lexical passages from `tests/fixtures/acoustic-english.md` and `tests/fixtures/acoustic-chinese.md` were generated with checkpoint-default independent paragraph sampling and the selected profile's grouped chunks. A follow-up Chinese test compared profiles with natural punctuation and no inserted inter-sentence Latin spaces. Rate CV is the population coefficient of variation of words/second (English) or Han characters/second (Chinese) across generated chunks. Cepstral cosine is mean pairwise cosine of speech-active MFCC centroids computed with the existing NumPy/SciPy environment; it is a coarse spectral similarity proxy affected by phonetic content and chunk length.

| Metric | English baseline | English selected | Chinese baseline | Chinese selected |
|---|---:|---:|---:|---:|
| Generated chunks | 4 | 2 | 4 | 2 |
| Audio duration (s) | 15.28 | 14.32 | 19.52 | 22.96 |
| Inference RTF | 0.488 | 0.499 | 0.453 | 0.448 |
| Rate CV | 0.245 | 0.035 | 0.311 | 0.026 |
| Cepstral cosine | 0.936 | 0.984 | 0.627 | 0.954 |

These results favor moderate fixed-seed sampling with context-aware grouping for the two test passages. The fixed seed makes the tested same inputs repeatable. Acoustic conditioning across independent calls is unavailable through this checkpoint's CustomVoice interface. Speaker-verification and perceptual pronunciation/naturalness require separate evaluation.

During the earlier independent-chunk upgrade, a native WebKit playback run used the previous application and the grouped implementation, the identical passages, speakers, instructions and 1× playback. It measured `playing` events and natural transitions in the performance log:

| Metric | English baseline | English selected | Chinese baseline | Chinese selected |
|---|---:|---:|---:|---:|
| TTFA (s) | 1.144 | 3.711 | 0.832 | 6.104 |
| Longest inter-chunk gap (ms) | 1965 | 81 | 3670 | 79 |
| Generated audio (s) | 14.88 | 14.32 | 22.64 | 22.96 |
| Native inference RTF | 0.476 | 0.468 | 0.448 | 0.442 |

At that earlier stage, combined first chunks increased TTFA because playback awaited a completed WAV chunk. Both selected native exports were byte-identical to the corresponding controlled A/B joined samples. A five-chunk playback test verified additional lookahead when a ready chunk and remaining playback totaled 7.76 seconds against the 8-second buffer target. Closing during the resulting prefetch terminated the worker and cleared the temporary audio.

To reproduce the experiment, close the reader and run:

```sh
~/qwen-tts-env/bin/python scripts/acoustic_benchmark.py
~/qwen-tts-env/bin/python scripts/acoustic_benchmark.py --chinese-punctuation
```

WAVs (individual chunks, joined baseline and candidate passages, same-input repeats) and JSON metrics remain in `.runtime/acoustic-ab/run-*` for manual comparison. They are isolated from the normal temporary playback pool, excluded from Git, and remain available after the reader quits. Remove retained runs explicitly when finished listening, with the reader closed:

```sh
~/qwen-tts-env/bin/python scripts/acoustic_benchmark.py --clean
```

### Continuous section validation

The old independent-chunk implementation and the new streaming implementation read the same longer passages in `tests/fixtures/section-english.md` and `tests/fixtures/section-chinese.md`, with the selected profile, Ryan/English and Vivian/Chinese, and the audiobook instruction. The native playback runs used 1.25× speed. The old TTFA is based on WebKit's `playing` event; the new TTFA is based on advancing native audio-render frames observed by the UI. Both measure the software playback start.

| Metric | English independent | English continuous | Chinese independent | Chinese continuous |
|---|---:|---:|---:|---:|
| Generator calls | 5 | 1 | 6 | 1 |
| First audio yield (s) | 0.783 | 0.908 | 0.557 | 0.590 |
| TTFA (s) | 6.638 | 1.485 | 7.691 | 1.172 |
| Audio duration (s) | 55.92 | 55.60 | 78.24 | 80.40 |
| Native inference RTF | 0.461 | 0.467 | 0.473 | 0.481 |
| Peak MLX allocation (GB) | 4.14 | 4.23 | 4.17 | 4.26 |
| Longest intra-section transition (ms) | 154 | 0 | 195 | 0 |
| Transcription error rate | 0/116 words | 0/116 words | 5/242 characters (2.07%) | 3/242 characters (1.24%) |

The continuous sections started playback with 1.92 seconds of generated PCM, while their workers were still synthesizing. Both completed without playback underruns. A separate two-heading test verified adaptive prefetch and an automatic section transition with a 90 ms measured gap. Both native exported WAVs exactly matched the controlled continuous-generation WAVs. The section planner preserved every lexical input character. A separate **test-only local multilingual Whisper-small 4-bit** recognizer transcribed the four synthetic recordings after the TTS worker exited; Chinese comparisons normalized traditional to simplified script. All four final marker phrases were recognized and all comparisons had zero recognized deletions or insertions. The Chinese differences were substitutions, which may be recognition or pronunciation errors. This measures output completeness for these passages; arbitrary text remains subject to the model’s generation behavior. A/B listening remains necessary to assess identity and naturalness. The optional validation checkpoint was temporarily downloaded and removed, and the application still uses the original TTS model and installed environment only.

For the deterministic generator comparison, close the reader and run:

```sh
~/qwen-tts-env/bin/python scripts/section_benchmark.py
```

The section A/B directory `.runtime/section-ab/run-*` retains joined WAVs, individual inference recordings, terminal excerpts, and JSON metrics. The native comparison and local recognition results are also retained with the measured run. To repeat the optional completeness test with a compatible local Whisper checkpoint and its processor/tokenizer, run `scripts/section_transcribe.py <local_whisper_checkpoint> <run_directory>` using the existing Python environment. The test used the public [MLX Whisper-small 4-bit checkpoint](https://huggingface.co/mlx-community/whisper-small-mlx-4bit) and standard [Whisper-small tokenizer and processor files](https://huggingface.co/openai/whisper-small). For that legacy NPZ checkpoint, a temporary safetensors copy excluded the non-parameter `alignment_heads` metadata to permit strict loading with the installed MLX Audio version. ASR runs separately from the app. Remove retained A/B recordings explicitly while the reader is closed:

```sh
~/qwen-tts-env/bin/python scripts/section_benchmark.py --clean
```

### Reference-conditioned experimental modes

Choose **Synthesis mode** in Voice settings.

- **CustomVoice (baseline)** uses the selected speaker and instruction as before.
- **Base · speaker embedding** uses the approved 24 kHz mono reference waveform with no reference transcript. MLX Audio's Base path derives its speaker embedding for each independent section.
- **Base · reference + transcript** uses the same waveform and exact reference transcript through native in-context learning (ICL). The Base model conditions the autoregressive talker on reference codec tokens, transcript embeddings and a speaker embedding, and primes the streaming decoder with the reference tail. The output contains only newly synthesized target text.

Select explicit English or Chinese and the desired speaker, style and instruction. Pick a saved reference, preview it at the current playback speed, and verify that its spoken words match the displayed transcript. Approve it when its delivery is acceptable. **Generate new reference** uses CustomVoice and a new random seed to produce another candidate. Old approved recordings remain selectable. Changing a reference or voice settings stops the current read, so every playback run and export uses one immutable reference ID. The instruction and speaker settings define the reference creation and lookup; the installed Base API rejects direct CustomVoice instruction/speaker arguments. Other languages remain available in CustomVoice.

The reusable `src/reference_conditioning.py` module provides reference storage and native Base generation. A decoded waveform is reused in memory until its reference or checkpoint changes. MLX Audio 0.6.12 internally caches ICL reference codec and transcript tokens; the app bounds that cache to the selected reference. The installed API has no public argument to pass a precomputed speaker embedding, and the implementation recomputes it for every request in both conditioned modes. No model monkeypatching, artificial continuation, native speed parameter, or audio normalization is used. ICL enforces a repetition penalty of at least 1.5 internally, while the remaining selected sampling parameters and per-section seed are preserved. The 650-unit section cap, streaming decoder, adaptive buffering and native playback speed are unchanged.

Saved reference WAVs, transcript metadata and explicit approval markers reside in `.runtime/references/`. They are intentional reusable recordings, separate from disposable playback audio in `.runtime/audio/`. They survive document changes and application quit. Reference settings and approvals are local, and neither the recordings nor model weights are included in Git.

#### Controlled Vivian / Calm experiment

The benchmark uses the exact Calm instruction, Vivian, explicit English and Chinese, 1.25× playback, two short and three longer sections per language with identical text for A/B/C. The candidate references are 14.72 s (English) and 24.48 s (Chinese). Both remain pending user listening approval. Measured direct inference aggregates across the five sections per language:

| Language | Mode | Audio (s) | RTF | Peak MLX (GB) | Short first yield (s) | Long first yield (s) |
|---|---|---:|---:|---:|---:|---:|
| English | A · CustomVoice | 96.16 | 0.435 | 4.20 | 0.47 | 0.45 |
| English | B · embedding | 83.44 | 0.453 | 4.20 | 1.39 | 0.47 |
| English | C · ICL | 72.72 | 0.484 | 4.70 | 2.43 | 0.62 |
| Chinese | A · CustomVoice | 108.56 | 0.435 | 4.20 | 0.46 | 0.45 |
| Chinese | B · embedding | 87.28 | 0.438 | 4.22 | 0.45 | 0.47 |
| Chinese | C · ICL | 86.72 | 0.480 | 5.13 | 1.18 | 0.71 |

The first ICL request per language encodes the reference; subsequent requests hit the native code cache. The third long section was added in a separate sequential run using the same immutable reference, so its ICL timings include a fresh reference encoding. A separate component timing run measured reference WAV loading at 3–19 ms, speaker embedding extraction at 16–32 ms, and cold codec encoding at 207 ms (English) and 434 ms (Chinese). Repeating that encoding took 79 and 123 ms respectively, which the native ICL code cache avoids on subsequent sections in the same reading. These component timings exclude the autoregressive prefill and decoder priming costs.

| Acoustic proxy across sections | A · CustomVoice | B · embedding | C · ICL |
|---|---:|---:|---:|
| English short rate CV | 10.8% | 21.5% | 0.2% |
| English long rate CV | 10.9% | 7.3% | 4.0% |
| Chinese short rate CV | 23.7% | 2.2% | 1.0% |
| Chinese long rate CV | 14.2% | 4.6% | 3.1% |
| English short section-median pitch range (Hz) | 61.9 | 23.8 | 7.9 |
| English long section-median pitch range (Hz) | 19.8 | 5.1 | 1.9 |
| Chinese short section-median pitch range (Hz) | 13.1 | 13.2 | 5.9 |
| Chinese long section-median pitch range (Hz) | 15.1 | 8.9 | 5.9 |

Coefficient of variation (CV) uses text characters per generated audio second. RMS energy ranges across sections were 0.1–2.7 dB. These limited proxies are sensitive to words, phonetics and silence. They support further listening to ICL but cannot establish emotional consistency, naturalness or speaker identity. CustomVoice remains the default pending manual listening.

Native WebKit/AVFoundation playback of both short documents at 1.25× measured:

| Language | Mode | TTFA (s) | First yield (s) | Inter-section gap (ms) | Underruns |
|---|---|---:|---:|---:|---:|
| English | A | 1.087 | 0.518 | 98 | 0 |
| English | B | 1.757 | 0.609 | 88 | 0 |
| English | C | 2.233 | 1.635 | 117 | 0 |
| Chinese | A | 1.710 | 0.486 | 167 | 0 |
| Chinese | B | 1.673 | 0.512 | 99 | 0 |
| Chinese | C | 2.322 | 1.797 | 95 | 0 |

TTFA includes checkpoint switching when required. All six exports matched the controlled joined recordings byte-for-byte. The same worker PID handled all modes; MLX active allocation fell below 0.3 MB before each new model load (switches took 630–679 ms). Navigation, pause/resume, reference regeneration and explicit cancellation were exercised while the worker was synthesizing; shutdown during ICL inference cancelled in 237 ms, terminated the worker gracefully in 406 ms and cleared temporary audio. The native UI candidate list, preview decoding, approval and regeneration cancellation were also tested. The test-only approval markers and candidates were removed, leaving the two original pending candidates.

Text completeness was checked with the separate local multilingual Whisper-small 4-bit model for each of 30 target sections and both references, after TTS exited. The English reference was recognized exactly (34 words); the Chinese reference had two written-character substitutions of homophones (的/地) and zero insertions or deletions (51 characters). All target sections ended below the model limit.

| Language | Mode | Reference units | ASR substitutions | Deletions | Insertions |
|---|---|---:|---:|---:|---:|
| English | A | 193 words | 0 | 0 | 0 |
| English | B | 193 words | 2 | 1 | 0 |
| English | C | 193 words | 0 | 0 | 0 |
| Chinese | A | 296 characters | 8 | 0 | 0 |
| Chinese | B | 296 characters | 6 | 0 | 0 |
| Chinese | C | 296 characters | 6 | 0 | 1 |

The English B deletion is the recognizer's joined spelling of “flower beds”. Chinese comparisons normalize traditional/simplified script, and residual substitutions can reflect either recognition or pronunciation. The results are an automated completeness check; the reference candidates and delivery still require listening confirmation. The test-only ASR checkpoint was removed after validation.

To reproduce with the reader closed:

```sh
~/qwen-tts-env/bin/python scripts/reference_benchmark.py custom run-conditioning
~/qwen-tts-env/bin/python scripts/reference_benchmark.py base run-conditioning
~/qwen-tts-env/bin/python scripts/reference_benchmark.py profile run-conditioning
```

The two inference phases run in separate processes under the reader's session lease. The run directory `.runtime/reference-ab/run-conditioning/` contains labelled A/B/C individual-section and joined WAVs, raw per-section timing, pitch/energy/rate metrics, and reference copies. The optional `scripts/reference_transcribe.py <local_whisper_checkpoint> <run_directory>` checks each reference and section with a separately loaded multilingual Whisper model. Play the joined samples at 1.25× for comparison across boundaries. Remove the retained experiment recordings with `scripts/reference_benchmark.py clean run-conditioning` while the reader is closed; reusable saved references are unaffected.

## Shutdown

Close the window or choose Quit (Command+Q). The app stops its dedicated inference process, including during synthesis, with a bounded forced-termination fallback. After confirming the worker has exited, the app removes its temporary audio directory. The current checkpoint stays loaded until a synthesis request requires the other checkpoint or the app quits. The application uses an in-process JavaScript bridge and has no listening HTTP server, login item or background service.

## Performance tracing

The app appends JSON Lines to `.runtime/performance.log`. Each record has a UTC timestamp, a monotonic timestamp and a unique session ID. Document, playback run, job and section IDs correlate UI events and worker activity; the historical `chunk_index` field remains an alias of `section_index`. The active trace and four rotated files are limited to 1 MB each (5 MB total). These files are excluded from Git and survive normal quit and relaunch. No document text, filenames, voice instructions or audio payloads are recorded in the performance trace.

The trace includes startup and model readiness, Markdown parsing and section/independent/original chunk counts, job queue/dispatch, first synthesis yield, inference and generated audio duration, RTF, MLX active/peak/cache bytes where available, prefetch, cache hits, packet delivery, native rendering, buffering, cancellation, export, worker termination and cleanup. It also records speaker/language selections, a session-scoped instruction digest for correlation, sampling profile and seed, estimated/available playback buffer durations and adaptive prefetch decisions. Reference mode and opaque reference ID, model switch/unload timing and MLX allocation, and waveform and ICL cache reuse are also recorded. A normal shutdown writes `session_summary` with event counts, timing aggregates and weighted RTF (total completed inference time divided by generated audio duration).

- `startup_ms` starts at Python application entry. `ui_ready` marks the bridge/UI becoming available and `model_ready` marks loaded weights and tokenizer.
- `queue_ms` in `inference_start` is measured from backend enqueue to worker inference start. `first_yield_ms` is the time until the first MLX streaming yield. Input token counts, output codec token counts, packet count, context limit and output-limit termination are recorded.
- `ttfa_ms` measures the UI play request to advancing native audio-render frames, including queue time, initial packet generation, transfer and startup buffering; it is observed at the UI polling cadence. Cached replay and resume are distinguishable by the `cache_hit` flag and `reason`.
- `audio_packet_received` records the packet offset, frame count, sample rate, size, available audio duration and worker-to-application pipe latency (`packet_transfer_ms`). Audio bytes are never included in the trace.
- `inter_chunk_buffer` records the gap between one section ending and the next section starting (historical event name). `audio_underrun` and `inter_packet_buffer` record intra-section buffer starvation and refill delays. Python/worker durations use `time.monotonic_ns()` and browser durations use `performance.now()` in its own clock domain. Frontend records also carry client wall time for correlation. Native shutdown may interrupt playback before a final event reaches the UI bridge; those records identify backend-observed durations separately.

View the latest events with `tail -n 20 .runtime/performance.log`. RTF below 1 means faster synthesis than the length of the generated audio; playback speed and individual inter-section gaps are recorded separately.

## Restore from GitHub

Clone this repository, then run `./scripts/build.sh`. Rebuilding will restore the GUI dependencies and application bundle. The existing model and Python environment live outside the checkout. For an alternate machine, configure the local environment/model paths before building. Personal preferences, trace logs and temporary audio are local to each checkout. Explicitly exported WAVs remain at their chosen destinations.

```sh
PYTHONPATH=src PYTHONDONTWRITEBYTECODE=1 ~/qwen-tts-env/bin/python -m unittest discover -s tests -v
```

Upstream [Qwen3-TTS](https://github.com/QwenLM/Qwen3-TTS) and [MLX Audio](https://github.com/Blaizzy/mlx-audio).
