# QwenTTS Reader

A local Markdown reader and editor for Apple Silicon Macs. Open a document to read or listen, then switch to editing whenever you need to change a line. Speech synthesis runs offline with Qwen3-TTS and MLX Audio.

![Split Editor showing the formatting toolbar, bilingual preview, Saved indicator and 1.1× playback](docs/editor.png)

[v1.1.1](https://github.com/jheeeenn/QwenTTS_Reader/releases/tag/v1.1.1) fixes a freeze when closing the window or quitting after saving a new document.

## Read, edit and listen

Existing files open in **Reader**. Choose **Edit** for a syntax-highlighted editor alongside a live preview. New documents start in this split view. **Source** gives the editor the whole workspace.

| Action | Shortcut |
|---|---|
| New · Open · Close | ⌘N · ⌘O · ⌘W |
| Save · Save As | ⌘S · ⇧⌘S |
| Reader · Split Editor · Source Editor | ⌘1 · ⌘2 · ⌘3 |
| Bold · Italic · Link | ⌘B · ⌘I · ⌘K |
| Find and replace · Undo · Redo | ⌘F · ⌘Z · ⇧⌘Z |
| Play or pause · Stop | ⌘Return · ⌘. |
| Previous · Next paragraph | ⌘[ · ⌘] |
| Voice settings · Export WAV | ⌘, · ⇧⌘E |

Use the toolbar above either editor to format text, add headings and lists, or insert quotes, links and code. The same commands are available under **Edit → Markdown**.

**Saved** appears beside the model status when your draft matches the saved file. New documents and edits show **Not saved**. Click the indicator or press ⌘S to save. Use **File → Open Recent** to revisit a document.

The app works with one UTF-8 document at a time, up to 5 MB. It prompts before discarding unsaved changes. If another app changes the file, Save As lets you keep a separate copy.

**Edit while listening.** Choose a playback speed from 0.5× to 2×, including 1.1× for a slight increase. Each reading uses a snapshot. Typing updates the preview while playback, pause, resume and navigation continue using the original text. Stop and press Play to hear the latest edits. WAV export uses the draft at the start of export.

## Voice settings

| Mode | Best for |
|---|---|
| **Base + ICL** (default) | Consistent narration using a reference recording and its transcript |
| Base + Speaker Embedding | Matching a speaker from a recording alone |
| CustomVoice | Exploring preset voices and creating new references with written instructions |

For either Base mode, select English or Chinese, choose a speaker and style, then generate or select a reference. Preview it, check the transcript and approve the recording. Both modes share one Base checkpoint. CustomVoice also supports reading without a reference.

The reader streams audio as it generates each section. A single worker loads one checkpoint at a time. Temporary speech is cleared when switching documents or quitting. Approved recordings and candidates stay in `.runtime/references/`. Exported WAVs stay where you save them.

## Build and launch

Use macOS 15 or later on Apple Silicon with Xcode Command Line Tools and Python 3.11. Install the [pinned packages](requirements.txt) in your Python environment. The default is `~/qwen-tts-env`.

Place both checkpoints, including their bundled speech tokenizers, under `~/.lmstudio/models/mlx-community/` (approximately 2.9 GiB each).

- [Qwen3-TTS-12Hz-1.7B-CustomVoice-8bit](https://huggingface.co/mlx-community/Qwen3-TTS-12Hz-1.7B-CustomVoice-8bit)
- [Qwen3-TTS-12Hz-1.7B-Base-8bit](https://huggingface.co/mlx-community/Qwen3-TTS-12Hz-1.7B-Base-8bit)

From the repository root, run

```sh
./scripts/build.sh
open 'dist/QwenTTS Reader.app'
```

Keep the app in `dist/` alongside the project. The build installs local GUI dependencies if needed. [CodeMirror](src/ui/vendor/LICENSES.txt) is bundled for offline editing. To use different paths, set `QWEN_TTS_PYTHON` when building and configure `model_path` and `base_model_path` in `config.local.json`.

## Project background

QwenTTS Reader grew out of a narration experiment for 大肥鱼 (Big Fish), a future AI companion project. In the owner's subjective listening tests on long English and Chinese documents, ICL gave the most consistent voice, emotion and accent. Playback felt seamless, with slight acceleration within long sections. Conversational latency and deliberate emotional expression remain separate research questions.

[Original listening evaluation and measurements](https://github.com/jheeeenn/QwenTTS_Reader/blob/v1.0.0/README.md#experimental-evaluation)
