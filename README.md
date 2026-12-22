# QwenTTS Reader

A standalone, offline Markdown-to-speech reader for Apple Silicon macOS, powered by Qwen3-TTS and MLX Audio.

QwenTTS Reader is a completed experimental application and a preliminary text-to-speech study for the future **大肥鱼 (Big Fish)** AI companion project. It explores how reusable acoustic references affect the consistency of long-form narration in English and Chinese.

![QwenTTS Reader displaying a sample Markdown document in Base + ICL mode](docs/screenshot.png)

## Features

- Read Markdown files aloud with a minimal native macOS interface.
- Stream speech as it is generated, with adaptive buffering, paragraph navigation, seeking and playback speed controls.
- Explore voices and speaking styles, preview references and approve recordings for reuse.
- Export the complete document as WAV audio.
- Run inference locally and offline. Temporary generated audio is cleaned up on document changes and quit, while explicitly saved references and exports are retained.

## Synthesis modes

| Mode | Conditioning | Intended use |
|---|---|---|
| CustomVoice | Predefined speaker and text instructions | Voice exploration and reference generation |
| Base + Speaker Embedding | Reference speaker embedding | Lightweight reference-based synthesis |
| **Base + ICL** | Reference audio, transcript and speaker conditioning | Preferred mode for consistent narration |

Base + ICL is the default for fresh configurations. Both Base modes share the same model checkpoint. Existing voice preferences and approved references are preserved.

### Architecture

Markdown is divided into bounded reading sections around semantic boundaries. A single inference worker runs one Qwen3-TTS checkpoint at a time and streams incremental audio to native AVFoundation playback. Within each section, synthesis maintains its autoregressive context. Reference-conditioned modes use a fixed approved recording throughout the reading session. The reader operates without a network connection.

## Installation

Requires Apple Silicon macOS 15 or later, Xcode Command Line Tools, Python 3.11 and the local MLX Audio environment. The default environment is `~/qwen-tts-env`.

The existing environment should contain the pinned packages in [requirements.txt](requirements.txt). The application uses these two local checkpoints, each with its bundled speech tokenizer:

| Checkpoint | Default location under `~/.lmstudio/models/mlx-community/` |
|---|---|
| CustomVoice | `Qwen3-TTS-12Hz-1.7B-CustomVoice-8bit` |
| Base | `Qwen3-TTS-12Hz-1.7B-Base-8bit` |

Both were obtained from [MLX Community on Hugging Face](https://huggingface.co/mlx-community) and occupy approximately 2.9 GiB each in the tested installation.

From the repository root:

```sh
./scripts/build.sh
open 'dist/QwenTTS Reader.app'
```

The build uses the existing environment and installs local GUI dependencies if needed. Keep the app bundle inside the project’s `dist/` directory. For differently located Python or model installations, set `QWEN_TTS_PYTHON`, or configure `model_path` and `base_model_path` in `config.local.json`.

### Usage

1. Open or drop a Markdown document.
2. Choose a synthesis mode, speaker, language and style.
3. For either Base mode, select English or Chinese. Generate or choose a reference, preview its voice and transcript, then approve it.
4. Press Play. Adjust playback speed or navigate through the document as needed.
5. Use **Export audio** to save the complete narration as WAV.

CustomVoice generates reference candidates using the selected voice instruction. Base modes derive their delivery from the approved reference. Saved references live in `.runtime/references/`; disposable playback audio is stored separately.

## Experimental evaluation

The project owner manually listened to long English and Chinese Markdown documents, comparing all three synthesis modes. The table reports **subjective listening evaluations**. No standardized benchmark or instrumented acoustic measurement was used for these ratings.

| Evaluation criteria | Base + ICL result |
|---|---|
| Speaker identity | Passed — consistent |
| Emotional consistency | Passed — nearly unchanged |
| Accent consistency | Passed — negligible variation |
| Streaming performance | Passed — seamless in observed tests |
| Section transitions | Passed — minimal audible silence |
| Long-document stability | Passed |
| Speaking-rate consistency | Acceptable — gradual acceleration within sections |
| Human-like naturalness | Acceptable for narration |
| AI companion suitability | Requires further evaluation |

Base + ICL demonstrated substantially better perceptual consistency than CustomVoice. Speaker embedding improved identity and emotional consistency but exhibited occasional accent changes. ICL offered the best overall balance of identity, emotion, accent and playback continuity. No meaningful playback performance degradation was perceived during manual listening.

English synthesis was perceived as slightly better than Chinese, despite using Vivian. The reason for this language-quality difference has yet to be established.

### Controlled experiment

Earlier bilingual tests compared independently generated sections using Vivian, the Calm instruction, and the same passages. Native playback ran at 1.25×, with zero underruns in all six short-document comparisons.

| Mode | English TTFA | Chinese TTFA | Peak MLX memory (English / Chinese) |
|---|---:|---:|---:|
| CustomVoice | 1.09 s | 1.71 s | 4.20 / 4.20 GB |
| Speaker Embedding | 1.76 s | 1.67 s | 4.20 / 4.22 GB |
| ICL | 2.23 s | 2.32 s | 4.70 / 5.13 GB |

TTFA measures the time from pressing Play to audio playback, including checkpoint switching where required. These measurements describe the tested local installation. The [benchmark script](scripts/reference_benchmark.py) and [test passages](tests/fixtures/) remain available for reproduction.

## Known limitations and research opportunities

| Current limitation | Potential future improvement |
|---|---|
| Gradual speaking-rate acceleration within long sections | Duration-aware generation, pacing control or adaptive speech-rate correction |
| Minor pronunciation and accent variation | Higher-quality language-specific reference recordings |
| Limited human-like naturalness compared with frontier TTS | Evaluate more capable TTS models and improved acoustic conditioning |
| Emotional controllability not comprehensively evaluated | Develop and evaluate an emotion-specific reference library |
| Conversational latency not comprehensively evaluated | Benchmark short conversational responses and first-audio latency |
| Model-specific conditioning | Introduce a model-independent TTS interface in future projects |

These are research opportunities for future projects. The model is suitable for local narration, while its suitability as the final voice engine for 大肥鱼 remains open. That companion will demand greater naturalness, character identity, accent consistency and intentional emotional expression.

## Project status

**Completed — experimental application, v1.0.0.**

The original experimental objectives have been achieved. The reader is a functional local narration tool with three selectable synthesis modes. Further TTS research will take place separately as part of the future 大肥鱼 companion project.
