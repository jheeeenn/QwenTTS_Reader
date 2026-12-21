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

Open or drop a Markdown document, choose any of the nine speakers, select language and speaking style, and edit the natural-language voice instruction. Press Play as soon as the model is ready. The reader synthesizes manageable text chunks and prefetches the next chunk during playback. The timeline seeks within the current audio chunk. Click a paragraph or use previous/next to navigate. Export audio generates any missing chunks and opens a save dialog for a complete WAV file.

The preview excludes active HTML and external resource loading. Code fences are rendered but skipped in speech, and Markdown links are read by their labels. Preferences and content-addressed audio cache files live in `.runtime/` and are excluded from Git. You can clear the cache while the app is closed by removing `.runtime/audio`.

## Shutdown

Close the window or choose Quit (Command+Q). The app stops its dedicated inference process, including during synthesis, with a bounded forced-termination fallback. The model remains loaded for the session. The application uses an in-process JavaScript bridge and has no listening HTTP server, login item or background service.

## Restore from GitHub

Clone this repository, then run `./scripts/build.sh`. Rebuilding will restore the GUI dependencies and application bundle. The existing model and Python environment live outside the checkout. For an alternate machine, configure the local environment/model paths before building. Personal preferences and generated audio are local to each checkout.

```sh
PYTHONPATH=src PYTHONDONTWRITEBYTECODE=1 ~/qwen-tts-env/bin/python -m unittest discover -s tests -v
```

Upstream [Qwen3-TTS](https://github.com/QwenLM/Qwen3-TTS) and [MLX Audio](https://github.com/Blaizzy/mlx-audio).
