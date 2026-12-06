<p align="center"><img src="packaging/brand/ushi-logo-main.png" alt="ushi" width="360"></p>

# ushi 

Local, real-time speech-to-text with screen capture. Narrate what you're doing on screen, record a call or play a YouTube talk -- ushi transcribes it with local models, keeps screenshots (on a hotkey or automatically) next to the words they belong to, and turns the result into a readable document with an LLM.

> 📝 **Article about this project:** [hybrismart.com](https://hybrismart.com/2026/10/25/voice-screen-local-models-en/) (also in [Russian](https://hybrismart.com/2026/10/25/voice-screen-local-models/) and [Ukrainian](https://hybrismart.com/2026/10/25/voice-screen-local-models-ua/)) · 🎬 [Demo video](https://www.youtube.com/watch?v=Jt3NA4wziVs)

**[⬇ Download the app](https://github.com/raliev/ushi/releases/latest)** for macOS, Windows or Linux -- everything is inside, nothing else to install ([details](#download)).

## What it does

- **Transcribes on your computer.** Your microphone, a call in Teams, Zoom or Meet, an audio or video file, or a whole queue of YouTube links. Russian, English and many other languages. The audio never leaves the machine.
- **Knows who is speaking.** Speakers are told apart while you record. Name a voice once, and ushi recognizes that person by voice in the next meetings.
- **Handles calls on speakers.** When your microphone picks up the other side of a call, their words aren't written down a second time as yours.
- **Keeps what was on screen.** Screenshots on a hotkey, or automatically whenever the slide or scene changes, placed next to the words they belong to. Their text is read too.
- **Turns a recording into a document.** A readable annotated transcript with a summary, real names, topics and screenshots inline. You can also get a short summary, or a list of facts: who said what, and when.
- **Answers questions about a meeting.** Chat about a recording, even while it is still running.
- **Organizes work by project.** One project per client, with its own knowledge, terms and voices. Teams and Zoom transcripts you already have can be imported.
- **Works with the AI you choose.** Claude Code, or an LLM API: Gemini, OpenAI, Anthropic, OpenRouter, DeepSeek, a company gateway such as EPAM DIAL, or a local model in Ollama or LM Studio. You can keep several and switch between them.
- **macOS, Windows and Linux**, with an English or Russian interface.

![ushi web UI: a TED talk recorded with auto frames -- the Beautified transcript with speakers, sections and slides inline; on the right, the auto frames with their classes](assets/web-ui.png)

## Download

The easiest way is the app: the web UI in its own window, with Python and all dependencies, the helpers and ffmpeg inside -- nothing to install.

**[⬇ Latest release](https://github.com/raliev/ushi/releases/latest)**

| Platform | File | Requires |
|---|---|---|
| macOS, Apple Silicon | `ushi-<version>-arm64-none-models.dmg` | macOS 14+ |
| macOS, Intel | `ushi-<version>-x64-none-models.dmg` | macOS 14+ |
| Windows | `ushi-Setup-<version>-x64.exe` | Windows 10/11 |
| Linux (x64) | `ushi-<version>-x86_64.AppImage` | glibc 2.35+ (Ubuntu 22.04+), `libportaudio2` |

- **Models** are not inside: each one is downloaded on first use, with progress on screen; after that everything works offline.
- **AI for Beautify and chat**: on first launch the app asks what to use -- [Claude Code](https://claude.com/claude-code) or an LLM API (Gemini, OpenAI, Anthropic, OpenRouter or any OpenAI-compatible server -- DeepSeek, a company gateway such as EPAM DIAL, local Ollama and LM Studio; several can be kept and switched). Recognition is always local.
- **The builds aren't notarized / code-signed by Apple or Microsoft.** macOS (from 1.4.1 every version is signed with the same certificate, so permissions granted once survive updates): open the app the first time via right-click → **Open** (macOS 15+: System Settings → Privacy & Security → **Open Anyway**), or run `xattr -cr /Applications/ushi.app`. Windows: SmartScreen says "Windows protected your PC" -- **More info** → **Run anyway**.
- **Linux**: `chmod +x ushi-*.AppImage` and run it (if it complains about FUSE: `sudo apt install libfuse2`). It transcribes the microphone, audio / video files and the Batch queue, and does Beautify, Summary, Facts and chat; global hotkeys, screenshots, screen auto frames and an app's audio are not available on Linux yet.
- **Permissions** (macOS): Microphone, Screen Recording (screenshots), Accessibility (selected text capture) and, for an app's audio, System Audio Recording. **Help** in the app has shortcuts to these settings.

To run from source instead, see [Setup](#setup); to build the app yourself, [macOS app](#macos-app), [Windows](#windows) and `packaging/build_app_linux.sh` (Linux).

## Features

**Recognition -- local only.** Audio and screenshots never leave the machine.
- Three engines, all on CPU with int8: [faster-whisper](https://github.com/SYSTRAN/faster-whisper) `large-v3-turbo` (default, any language, takes term hints), [GigaAM v3](https://github.com/salute-developers/GigaAM) (Russian, ~20× faster than Whisper) and [Parakeet TDT v3](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3) (mixed Russian/English) -- see [ASR engines](#asr-engines). Whisper uses an NVIDIA GPU when there is one.
- [Silero VAD](https://github.com/snakers4/silero-vad): only speech is recognized; Russian/English auto-detection; `[HH:MM:SS]` timestamps taken from the audio, so they stay right even when recognition lags behind.
- Term hints from the project notes (`--vocab-file`) and "heard → meant" corrections.
- **Several engines at once** (Engine → *Also*, `--extra-engines gigaam,parakeet`): the others' lines go to `transcripts/alt/`, and Beautify compares them with the main transcript and keeps the better wording. Slower and needs more memory.
- Optional speaker diarization ([SpeechBrain](https://github.com/speechbrain/speechbrain) ECAPA-TDNN): lines get speaker numbers live while recording, and the whole meeting is re-clustered when it ends; re-computable later without re-recording.

**Speakers and voices.**
- **Voice bank**: speakers are named by voice, not only numbered. Every project keeps the voices it has heard, and a **personal** bank keeps yours and those of people you meet in every project. See [Voice bank](#voice-bank).
- Name a voice once (click a speaker in the transcript, or **This is me**) and the next meetings are named by themselves. Names also come from an imported Teams transcript, the "Who said it" notes and, after your confirmation, Beautify's speaker names.
- **Who spoke** bar above the transcript; each voice can be listened to, renamed, merged with another one, split in two, or exported to a `.ushivoices` file for a colleague.

**Sources.**
- Microphone (it also hears the speakers -- YouTube, a call on speakers).
- One app's audio, e.g. Teams, Zoom, Meet in a browser -- alone or **app + mic** as `[Them]` / `[Me]` lines (Core Audio process taps on macOS 14.2+, WASAPI process loopback on Windows). Works with headphones, and on speakers too: the call leaking into the mic is recognized and dropped instead of becoming `[Me]`, while your own voice over it is kept (`--no-echo-filter` turns it off).
- Audio and video files: real-time with a player, or in the background as fast as recognition goes; a start/end range; frames taken straight from the video.
- **Batch**: a queue of YouTube links or video streams (`.m3u8`, or a pasted *Copy as cURL* for a video behind a login) → download (yt-dlp, subtitles as a second source) → transcribe → Beautify, each in its own project.

**Screen.**
- Global hotkeys: `Ctrl+Shift+S` -- screenshot of the capture area + OCR, `Ctrl+Shift+M` -- screenshot of the whole screen + OCR ([EasyOCR](https://github.com/JaidedAI/EasyOCR)), `Ctrl+Shift+W` -- paste the selected text into the transcript verbatim.
- Capture the full screen, an area or one window (even when covered).
- **Auto frames**: a frame every second, kept only when a new scene stays on screen (pixel triage + CLIP filter that drops talking heads); **Detect video** crops to the player inside a browser or call window. See [Auto frames](#auto-frames).
- Hide lines, screenshots and frames (one by one or "this and the similar ones"); **Pick** keeps the N frames that were talked about most.
- **Key frames**: every frame in a grid, click to keep or drop; or let the app suggest them -- similar frames grouped (a slide built up step by step counts as one; the last or the richest is kept) or a vision LLM looking at numbered contact sheets (its prompt is editable with the project's prompts). When a session has more frames than a reader needs (over ~1.5 a minute), the app suggests picking them before their text is read.
- **Describe**: a vision LLM describes a screenshot or frame; descriptions and OCR are condensed into screen notes for Beautify.

**Projects and knowledge.**
- A **project** is a folder anywhere on disk (one per client, say); its **transcripts** go to `<folder>/ushi/transcripts/`. The default project is the data folder itself (`projects/`). Projects page (`/projects`): add, rename, remove from the list.
- **Project knowledge** (`<folder>/ushi/knowledge/`, default: `ushi/knowledge/`): every Beautify in the project reads all of it. **Extract facts** writes one fact sheet per transcript (only new or changed ones; the prompt is editable per project); the files can be edited or deleted. Notes → **Send to project knowledge** adds corrections (e.g. "hybrids" → "Hybris") to the project's notes, and every new transcript starts with a copy of them (`python knowledge.py <project id>` from the console).
- **Import existing meetings**: a Teams/Zoom `.vtt`, `.srt` or Teams `.docx`/`.txt` becomes a transcript with its speakers and times (Projects page → *Import transcripts…*, Batch, or `python imports.py <files> --folder <id>`), ready to beautify.
- **Summary** and **Facts** of a session (Beautify menu → *Generate only summary* / *Extract facts*; their own tabs): facts are who said what, when and in what context -- `[F01]` entries with speaker, timestamp, context, statement, quote and `#type/` / `#topic/` tags, filterable by person and tag; they also go to the project knowledge. All prompts (Beautify, Facts, Summary) are editable.
- Batch can put its transcripts into any project (`--folder` on the command line) and extract facts after Beautify.

**Web UI and documents.**
- Live transcript, screenshots and frames panels, Start/Stop/Cut, auto-stop that can be moved while recording; English or Russian UI.
- **Beautify**: a full annotated HTML transcript -- a summary at the top (agreed, discussed, new and important, who said what, next steps), real speaker names, SUMMARY callouts (NEW / CONFIRMS / UPDATES in update runs), screenshots inline. Versions with logs and prompts; prompts editable per project; long transcripts processed in parts; a self-contained export with embedded images.
- **Ask**: chat about the recording while it is still running.
- **Beautify through an LLM API**: *Cancel* really stops the model (a local one no longer runs on for an hour); a model that starts going round in circles is stopped with a clear error; **Layout → App builds the frame** lets small local models write only the conversation, while the app builds the title, header, speakers and footer.
- **Several OpenAI-compatible endpoints** (DeepSeek, EPAM DIAL, a vLLM box, ...), each with its own name, host, model and key; switch between them in Settings → AI.
- **Notes** per project (who's who, terms, corrections, "who said it"), and an **external transcript** (Teams `.vtt`/`.docx`/`.txt`/`.srt`, YouTube subtitles) merged in: names from it, terms and times from ushi.
- Everything also works from the console (`main.py`, `beautify.py`, `batch.py`, `process_transcript.py`).

## Architecture

```
                  +-----------+
Microphone -----> | sounddevice|
                  +-----+-----+
                        |
                  float32 audio chunks
                        |
                  +-----v-----+       +------------------+
                  | Silero VAD | ----> | transcribe_queue |
                  +-----------+       +--------+---------+
                                               |
                                    +----------v-----------+
                                    | ASR engine (asr_engines)|
                                    +----------+-----------+
                                               |
                         +---------------------+---------------------+
                         |                                           |
                  +------v------+                             +------v------+
                  | Transcript  |                             | embed_queue |
                  |  (.txt file)|                             +------+------+
                  +-------------+                                    |
                                                           +---------v--------+
                                                           | SpeechBrain      |
                                                           | ECAPA-TDNN       |
                                                           | (speaker embeds) |
                                                           +------------------+

  +-------------------+       +----------+       +-----------+
  | screenshot_helper | ----> | OCR      | ----> | .txt next |
  | (Swift, global    |       | (EasyOCR)|       | to .png   |
  |  hotkeys)         |       +----------+       +-----------+
  +-------------------+
```

The system runs several threads concurrently:

1. **Audio capture** -- `sounddevice` streams microphone input at 16kHz mono
2. **VAD loop** (main thread) -- Silero VAD processes 32ms windows, detects speech start/end based on configurable silence threshold
3. **Transcription worker** -- dequeues speech segments, runs the ASR engine (Whisper / GigaAM / Parakeet), writes timestamped lines to the transcript file
4. **Embedding worker** (optional) -- computes speaker embeddings for phrase-level audio chunks for post-session diarization
5. **OCR worker** -- processes screenshots through EasyOCR, saves recognized text alongside images
6. **Screenshot helper** -- a native macOS binary (Swift/Carbon) that registers system-wide hotkeys and captures the full screen, an area or a single window (configurable via a JSON file it re-reads on every capture). It also provides the area/window picker overlays used by the web UI (`--select-region`, `--pick-window`, `--list-windows`, `--capture`)

The screenshot helper communicates with Python through stdout: it prints `SCREENSHOT:<path>` or `SELECTION:<base64>` lines that the main process reads and injects as markers into the transcript.

## Requirements

- macOS (screenshot helper uses Carbon/Cocoa APIs), or Windows 10/11 -- see [Windows](#windows)
- Python 3.10+
- ffmpeg (optional, for MP3 audio export)
- Screen Recording permission (for screenshots)
- Accessibility permission (for text selection capture)
- System Audio Recording permission (only for `--source app...`, macOS 14.2+)

## Setup

```bash
# Install Python dependencies
pip install -r requirements.txt

# Compile the screenshot helper
swiftc -O -o screenshot_helper screenshot_helper.swift \
    -framework Cocoa -framework Carbon -framework CoreGraphics
```

## Windows

Everything the web UI does works on Windows 10/11 too; the native macOS helpers have Python counterparts with the same command line and output (`native_helpers.py` picks the right one):

| macOS | Windows | |
|---|---|---|
| `screenshot_helper` (Swift) | `screenshot_helper_win.py` | Global hotkeys (`RegisterHotKey`), screenshots (`mss`), a window even when covered (`PrintWindow`), area / window pickers (tkinter overlay), auto frames, `Ctrl+Shift+W` selection via the clipboard |
| `audio_helper` (Core Audio taps) | `audio_helper_win.py` | **One app's audio** (WASAPI process loopback of the app's process tree) or **all system audio** (loopback of the default output device) |

Setup (Python 3.12; an NVIDIA GPU is used automatically when present):

```powershell
powershell -ExecutionPolicy Bypass -File setup_windows.ps1    # .venv + PyTorch (CUDA or CPU) + dependencies
.\webui.bat                                                    # http://127.0.0.1:8765
```

- **Calls (Google Meet, Slack huddles, Zoom, Teams, ...).** Pick *App + mic* and the app: *Google Chrome* (or Edge, Brave, ...) for Meet in the browser, *Slack*, *Zoom*, ... -- its audio becomes `[Them]`, the microphone `[Me]`. Only that app is recorded, with its child processes (the browser's audio service, Teams' WebView2), so music or notifications from other apps stay out; a browser is recorded with all its tabs. The app list shows those that have opened an audio session (● = playing now); an app that isn't running yet is waited for. **Use headphones**, or the microphone hears the other side too.
- Per-app capture (process loopback) works on Windows 11 and on Windows 10 2004+ (tested on 22H2, build 19045). Where Windows refuses it, the list offers only *All system audio* (everything the default output device plays) with a warning, and a recording set to an app falls back to it.
- **GPU.** `--device auto` (the web UI's default) runs Whisper in float16 on CUDA when there is a GPU (faster-whisper needs cuBLAS + cuDNN 9: `packaging/requirements-windows-cuda.txt`), and falls back to the CPU if they don't load. `--device cpu` forces the CPU.
- **Stop** sends `STOP` on the recorder's stdin (Windows has no SIGINT for child processes); Ctrl+C in the console works as before.
- **ffmpeg** is taken from `PATH`, else the static binary from `imageio-ffmpeg`.

**Windows app.** `ushi-Setup-<version>-x64.exe` installs the web UI as an app with everything inside (Python 3.12 and all dependencies, ffmpeg); models download on first use. Data lives in `%APPDATA%\ushi\data` (`%APPDATA%\Voice Rec\data` when upgrading from a Voice Rec install: the app keeps using it). Build it in Git Bash (needs [uv](https://docs.astral.sh/uv/) and Node 18+):

```bash
packaging/build_app_win.sh               # GPU=auto: bundles cuBLAS + cuDNN when this PC has an NVIDIA GPU
GPU=0 packaging/build_app_win.sh         # CPU only, smaller
MODELS=core packaging/build_app_win.sh   # also bundle models (see packaging/fetch_models.py)
cd app && VOICE_REC_PYTHON=..\.venv\Scripts\python.exe npm start   # dev run with the repo's venv
```

The bundled PyTorch is the CPU build (VAD, diarization, OCR, CLIP); Whisper uses the GPU through CTranslate2. The installer is not code-signed: on first start SmartScreen shows "Windows protected your PC" -- *More info* → *Run anyway*. Closing the app stops a running recording properly (it is finished and saved first).

## Usage

### Recording

```bash
# Basic recording (auto language detection)
python main.py myproject

# Specify language
python main.py myproject --lang ru

# With speaker diarization (2 speakers)
python main.py myproject --speakers 2

# Auto-detect number of speakers
python main.py myproject --speakers auto

# Save audio recording
python main.py myproject --save-audio

# Adjust silence threshold (seconds)
python main.py myproject --pause 2.0

# Another recognition engine (see "ASR engines")
python main.py myproject --engine gigaam
python main.py myproject --engine parakeet --vocab-file notes.md --vocab-correct
```

During recording:
- `Ctrl+Shift+S` -- take a screenshot of the capture area (Capture in the web UI: screen, area or window, cropped to its frame)
- `Ctrl+Shift+M` -- take a screenshot of the whole screen
- `Ctrl+Shift+W` -- capture selected text
- `Ctrl+C` -- stop recording

### Audio source

`--source` (the *Source* list in the web UI) picks what to transcribe:

```bash
# One app's audio and the microphone as two channels: lines marked [Them] / [Me]
./build_audio_helper.sh                 # Core Audio process taps, macOS 14.2+
./audio_helper --list                   # apps connected to Core Audio (bundle ids)
python main.py myproject 60 --source app+mic:com.microsoft.teams2

# Only the app's audio
python main.py myproject 60 --source app:com.microsoft.teams2

# An audio file (mp3, m4a, wav, video, ...; ffmpeg, or afconvert as a fallback);
# timestamps are positions in the file, no screenshots
python main.py myproject 60 --source file:meeting.m4a

# A video file, only 1:00-3:00, frames taken straight from the video (full resolution);
# as fast as the recognizer goes. Timestamps (transcript, frames) stay positions in the file.
python main.py myproject 60 --source file:talk.mp4 --start 1:00 --end 3:00 --auto-frames 1

# The same at playback speed, watching along in an ffplay window:
# Ctrl+Shift+S saves the video frame at the current position (not a screenshot)
python main.py myproject 60 --source file:talk.mp4 --start 1:00 --realtime --play
```

Batch: a queue of videos, each downloaded (yt-dlp, 3 at once), transcribed (one at a time, in the order the downloads finish) and optionally beautified (one at a time), each in its own project. The video's default subtitles (author-uploaded, else YouTube's captions in the original language) go into the project's external transcripts (Notes), bound to the session, and Beautify uses them. A failed or interrupted stage puts its task on hold with the reason; restarting it continues an interrupted transcription where it stopped. Besides YouTube links it takes HLS streams (`.m3u8`) and direct video file links. For a video that plays only after logging in to a site, open it in the browser, DevTools → Network → filter `m3u8` → right-click the request → Copy → **Copy as cURL (bash)**, and paste the whole command: its headers (Referer, cookies, Authorization) go along with every request of the download. Prefer the master `playlist.m3u8` (every quality; the best up to 1080p is taken) over a `480p/video.m3u8` variant. Copied sessions expire: a 401/403 means copying a fresh cURL. Header values stay on the server (the UI shows their names only, the log hides cookies and tokens). The web UI has it under **Batch** (`/batch`); from the console:

```bash
# tasks.csv: url[,project[,auto_frames[,beautify]]]  (header optional; project = video id, flags = 1 by default)
#            url: YouTube, .m3u8 or video file link; a whole cURL command (with its \ lines) works too
python batch.py run tasks.csv [--parallel 3]   # standalone; state in tasks.csv.state.json - run again to resume
python batch.py submit tasks.csv               # into the running web UI's queue
python batch.py list                           # the web UI's queue
```

A file run ends with `Processed 00:01:00 - 00:02:20 (stopped early; resume with --start 140.7)` (and a `source_done` event), so an interrupted run can be picked up from there. With `--control-stdin`, `MUTE` / `UNMUTE` pause and resume reading the file, and `SNAP [<sec>]` saves the video frame at `<sec>` (default: the current position). In the web UI these are the **Audio file**, **Video file (real-time player)** and **Video file (background)** sources: the player under the control strip sets the range (**Set start** / **Set end**), and in real-time mode plays in step with the recognizer.

`audio_helper` writes 16 kHz mono float32 to stdout, paced by the wall clock (zeros while the app is silent), so both channels share one timeline. Each channel has its own VAD. With `--speakers`, only `[Them]` lines are diarized. macOS asks for the *System Audio Recording* permission. Teams plays call audio from its `ModuleHost` helper process, which is grouped under the app. The web UI also has a **Cut** button that ends the current phrase without waiting for the pause (`CUT` on `--control-stdin`).

Output is organized per project:

```
projects/
  myproject/
    transcripts/
      transcript_20260618_143022.txt
    screenshots/
      screenshot_20260618_143045_123.png
      screenshot_20260618_143045_123.txt   # OCR result
    session_20260618_143022.pkl            # diarization data
```

### Web UI (studio)

A browser interface on top of the same recorder. The console mode above still works unchanged.

```bash
./webui.sh                      # or: python server.py  → http://127.0.0.1:8765
VOICE_REC_PYTHON=/path/to/python ./webui.sh --port 9000 --no-browser
```

- **Start / Stop**: runs `main.py` as a subprocess. Stop sends SIGINT, exactly like Ctrl+C.
- **Live transcript**: phrases appear as they're recognized, with a mic level meter and listening / transcribing state.
- **Screenshots panel**: each capture shows its pipeline status: Captured → Transcript → OCR → Beautified vN. `Snap` takes one without the hotkey.
- **Capture area**: full screen, a dragged **area**, or a specific **window**. A window is captured even when other windows cover it. Changes apply immediately, even mid-recording, so the UI itself can stay out of screenshots.
- **Beautify**: builds a *full* annotated transcript (every utterance, real speakers, a SUMMARY callout per topic, screenshots inline; *Update* runs mark the new part with NEW / CONFIRMS / UPDATES callouts against what was known before) through Claude Code (`claude -p`) or an LLM API (see **AI** below). Every press creates a new version:
  - *Update* (default) extends the previous version with the new material.
  - *Full rebuild* regenerates the whole document.
  - *Final* uses the diarized transcript and is also copied to `docs/` (self-contained, images embedded, plus a text-only version). When recording stops, the UI offers to build it.
  - Through an API, a long transcript is split into ~25,000-character parts at the longest pause, one request each; a cut-off answer is asked to continue.
  - Every version has a log (`vN.log`) and the prompt that went to the model; any earlier version can be opened. **Edit prompt(s)** in the Beautify menu changes the prompts for the current project only.
  - **Embed images** (next to *Open*) saves the shown version as `vN-emb.html` with every image embedded as a `data:` URI: one file that opens anywhere, to share without the `screenshots/` and `frames/` folders.
- **Ask**: chat about the transcript (live or saved) while recording keeps running. It follows up with only the new lines.
- **Notes**: one file per project, `projects/<name>/notes.md`, sent with every Beautify and Ask request as authoritative context: who's who, the client, terms that are often misheard. Edits are saved as you type.
- **AI**: Beautify and Ask run through Claude Code, or through an LLM API (Settings → AI): Gemini, OpenAI, Anthropic, OpenRouter, a local model in **Ollama** or **LM Studio** (no key; *Test* lists the installed models), or any OpenAI-compatible host (DeepSeek, vLLM, llama.cpp server, a company gateway such as EPAM DIAL). There can be several of those: each is its own card with a name, host, model and key, so switching is one click (the "Other (OpenAI-compatible)" card adds one). For local servers a *Thinking* switch turns the model's thinking off (faster, and a long transcript can't run out of context while it thinks). With an API, the Beautify menu also has **Layout**: *Model writes the whole document*, or *App builds the frame* for small models that copy the style example instead of writing up the transcript. *Cancel* closes the request, so the server stops generating too, and a reply that starts repeating itself is stopped.
- **Language**: English or Russian (the EN | RU switch in the top bar; `web/i18n.js`). The default follows the browser.

**Security.** The server has no login, so it only answers requests addressed to `127.0.0.1` / `localhost` (DNS rebinding) whose `Origin`, when a browser sends one, is the UI itself (other web pages can't drive it or open its WebSocket). Files under `/files/` are served with `script-src 'none'`. Beautify's Claude Code may write only into the session's folder (the transcript is untrusted input). To open the UI from another machine: `--host 0.0.0.0 --allow-host <name>` -- anyone who can reach the port then controls it.

Per-project settings (gear icon) live in `projects/<name>/project.json`:
- **Knowledge folder**: Claude Code runs there, so its MCP servers (e.g. `claude-context`) are available for callouts.
- **Style reference**: the HTML whose look to copy. Defaults to `templates/annotated_transcript_style.html`.

**Corrections and speakers from a selection.** Select text in the transcript or in a Beautified version and a popover offers two modes:

- *Fix text*: adds `- "heard" → "meant"` under `## Corrections` in the notes. Beautify and Ask apply it everywhere (other spellings too), and the recorder uses it as a vocabulary hint (`--vocab-file`).
- *Who said it*: adds `- "quote" <-- Name  (at HH:MM:SS)` under `## Who said it`. Beautify attributes that turn to the person and uses it to recognise the same voice elsewhere; an *Update* run re-checks speakers in the existing part as well. Names already known (from these lines or an external transcript) are suggested.

**External transcript.** Another tool's transcript of the same meeting (e.g. Microsoft Teams: `.vtt`, `.docx`, `.txt`, `.srt`) can be uploaded or dropped in the Notes tab. It usually has reliable speaker names but garbled brands and terms, while ours is the other way round, so Beautify merges the two: speakers from the external one, terms and times from ours, and anything ours missed recovered from it. Files go to `projects/<name>/external/` (the original, a normalized `<name>.transcript.txt` with merged `[HH:MM:SS] Speaker: text` turns, and `index.json`). Each file belongs to the session that was open when it was uploaded; click its label to use it for all sessions of the project instead. Ask is told about it too.

### Voice bank

With **Speakers** on, the meeting's speakers are not only numbered but named by voice. Every project has a bank of the voices heard in it (`<project folder>/ushi/voices/`), and there is one **personal** bank for your own voice and people you meet across projects (`.webui/personal-voices/`, or `$USHI_PERSONAL_VOICES`). Each confirmed meeting teaches the bank, so the next ones are named by themselves.

- **Naming**: click a speaker in the transcript → a name, *Same as…*, *New person* or **This is me** (your personal bank). The **Who spoke** bar above the transcript shows who was recognized and how sure; unsure matches are suggestions until you confirm them (*Confirm all*).
- **Where names come from**: your own choices; an imported Teams transcript (its names put on the matching voices); "Who said it" notes; names heard in the speech (*Names found*, the AI suggests, you confirm); Beautify's speaker names, which wait for your confirmation unless you let them teach the bank.
- **Project voices / Personal voices** (Projects page): listen to a voice, see what it said, rename, *Merge into…*, *Split in two*, delete. **Learn from old meetings** goes through the project's earlier recordings; **Re-identify all meetings** names them again with the current voices; **Check quality** tests the bank on its own meetings and tunes how sure it must be.
- **Share**: *Export* writes a `.ushivoices` file (optionally with the short voice recordings) for a colleague or another project; *Import* merges one in, nothing is replaced.

Transcript files keep `[Speaker N]`; names are applied when the transcript is read (`sessions/<sid>/speakers.json`). From the console:

```bash
python main.py myproject --speakers auto --voice-bank <project folder>/ushi/voices --voice-bank .webui/personal-voices   # --no-voice-learn: name, but don't learn
python voices.py list                                   # people in the default project's bank
python voices.py identify <project dir> <session id> --learn
python voices.py export team.ushivoices --clips         # / import team.ushivoices
python voices.py eval                                   # leave-one-meeting-out check of the thresholds
```

Beautify also works from the console:

```bash
python beautify.py myproject 20260928_110051 --mode full     # or: latest, --mode final
python beautify.py myproject 20260928_110051 --embed 3        # v3.html → v3-emb.html, images embedded (one file to share)
```

Files: versions in `projects/<p>/sessions/<sid>/vN.html` (+ `manifest.json`, transcript snapshots, `chat.json`, `events.jsonl`); notes in `projects/<p>/notes.md`; external transcripts in `projects/<p>/external/`; UI state in `.webui/`.

### macOS app

`ushi.app` is the web UI in its own window, with everything inside: Python 3.12 and all dependencies, the screenshot and audio helpers, ffmpeg. The [released DMGs](https://github.com/raliev/ushi/releases/latest) have no models (each is downloaded on first use); a build of your own can include all of them -- Silero VAD, Whisper large-v3-turbo, GigaAM v3, Parakeet v3, CLIP, ECAPA, EasyOCR -- and then works offline from the start. Apple Silicon or Intel (`ARCH=x64`), macOS 14+.

Build it (`app/dist/ushi-<version>-arm64.dmg`, ~4 GB with all models):

```bash
packaging/build_app.sh                 # Python runtime + models + helper + Electron → DMG
MODELS=core packaging/build_app.sh     # without Whisper/Parakeet (~1.5 GB smaller; downloaded on first use)
MODELS=none packaging/build_app.sh     # no models at all
REBUILD_PYTHON=1 packaging/build_app.sh   # after changing packaging/requirements-app.txt
cd app && npm start                    # dev run: repo sources, build/python, build/models
```

The steps are separate scripts: `packaging/build_python.sh` (relocatable [python-build-standalone](https://github.com/astral-sh/python-build-standalone) CPython in `build/python`, pinned deps from `packaging/requirements-app.txt`), `packaging/fetch_models.py` (clone-copies models from the local caches into `build/models`, downloads the missing ones), `app/` (Electron shell, `electron-builder` config in `app/package.json`).

How it runs: the app starts the bundled `server.py` on a free local port and opens it in a window. Data lives in `~/Library/Application Support/ushi/data` (`…/Voice Rec/data` for an install from before the rename; `projects/`, `.webui/`, `logs/server.log`); **File → Change Data Folder…** points it elsewhere, e.g. at this repo to reuse its projects. On first launch the bundled models are copied into `data/models` (an APFS clone: instant and no extra disk space when the app is in /Applications), so the libraries see a normal writable cache. Beautify and chat use [Claude Code](https://claude.com/claude-code) when it is installed (`claude` is looked up in the login shell's `PATH`), or an LLM API: Gemini, OpenAI, Anthropic, OpenRouter or any OpenAI-compatible host (Ollama, LM Studio, vLLM) -- chosen on first launch or in **Settings → AI** (`llm_api.py`; keys are kept in `.webui/secrets.json`, mode 600, or taken from `GEMINI_API_KEY`, `OPENAI_API_KEY`, ...). Code paths: `VOICE_REC_DATA` (data folder), `VOICE_REC_SILERO_DIR`, `VOICE_REC_RECORDER_PYTHON`; without them the console tools and `server.py` behave exactly as before.

Signing: with a "Developer ID Application" certificate in the keychain the build is signed with it, and notarized when `APPLE_ID`, `APPLE_APP_SPECIFIC_PASSWORD` and `APPLE_TEAM_ID` are set -- then it opens on any Mac with no warnings. Otherwise it is signed with a self-signed code signing certificate if the keychain has one (`MAC_SIGN_IDENTITY`, default `ushi signing`; Keychain Access → Certificate Assistant → Create a Certificate → type *Code Signing*; it does not have to be trusted). Every build then carries the same identity, so macOS keeps the Microphone / Screen Recording permissions when the app is updated; keep a `.p12` backup of the certificate, a new one means granting them once more. Without any certificate the app is signed ad hoc and the permissions are asked for again after every update. Either way, without a Developer ID, on another Mac the first launch is blocked as from an unidentified developer -- open it once via right-click → **Open** (macOS 15+: System Settings → Privacy & Security → **Open Anyway**), or run `xattr -cr "/Applications/ushi.app"`. macOS then asks for Microphone, Screen Recording (first screenshot) and Accessibility (selection capture) permissions; **Help** has shortcuts to these settings.

### Processing after the recognition

From the web UI and the Batch queue the recognizer stops after the text; the slower rest -- picking the key frames, reading the text on the kept ones (OCR), telling the speakers apart and naming them by voice -- is `postprocess.py`. After a recording the app asks whether to run it now, with Beautify after it or without; **Process** (next to Beautify) runs it again, whole or one step at a time. The Batch queue runs it as its own stage, picking the key frames as set for each video (all, only when there are too many, similar ones grouped, a vision model). Run from the console, `main.py` still does all of it itself.

```bash
python postprocess.py <transcript> <session id> --steps select,ocr,speakers --frames auto
```

### Re-diarization

If speaker labels need tuning, re-run diarization on saved session data without re-recording:

```bash
# Inspect embeddings and distance matrix
python rediarize.py myproject --debug

# Sweep threshold values to find optimal setting
python rediarize.py myproject --sweep

# Re-diarize with specific parameters
python rediarize.py myproject --speakers 2
python rediarize.py myproject --cluster-threshold 0.4
```

### Post-processing

Clean up transcripts using an LLM (Gemini, OpenAI, or OpenRouter). The LLM corrects speech recognition errors using OCR'd screenshot text as reference, then generates HTML output.

```bash
# Set API key
export GEMINI_API_KEY=...   # or OPENAI_API_KEY, OPENROUTER_API_KEY

# Process a day's transcripts
python process_transcript.py myproject 2026-06-18

# Date range
python process_transcript.py myproject 2026-06-17 --to 2026-06-18

# Time range within a day
python process_transcript.py myproject 2026-06-18 --time-from 14:00 --time-to 15:30

# Choose model/provider
python process_transcript.py myproject 2026-06-18 --model gpt-4.1-mini
python process_transcript.py myproject 2026-06-18 --provider openrouter
```

Output goes to `projects/myproject/docs/` as both `.txt` and `.html`.

## ASR engines

`--engine` picks the speech recognizer (`asr_engines.py`). All engines feed the same transcript format and word timestamps, so diarization, screenshots and the web UI work the same with each.

| Engine | Model | Languages | Notes |
|---|---|---|---|
| `whisper` (default) | faster-whisper `large-v3-turbo`, int8 | any, auto-detect | Supports vocab hints (`hotwords`); slowest on CPU; can hallucinate on silence |
| `gigaam` | GigaAM v3 e2e RNN-T (`gigaam-v3-e2e-rnnt`), int8 | Russian only | Best for Russian; punctuation, ё; `--lang en` is refused |
| `parakeet` | NVIDIA Parakeet TDT 0.6B v3, int8 | 25 European incl. ru/en, auto-detect | Good for mixed ru/en; weaker than GigaAM on Russian |

- `--asr-model` overrides the model: a Whisper size, or an onnx-asr name such as `gigaam-v3-e2e-ctc`.
- GigaAM and Parakeet have no `hotwords`. With `--vocab-correct`, `- "heard" → "meant"` lines from `--vocab-file` are applied to the output as replacements instead.
- Long phrases are split into ≤20 s (GigaAM) / ≤60 s (Parakeet) chunks at the quietest point, since the models degrade on long input.
- Models download into the Hugging Face cache on first use (GigaAM ~250 MB, Parakeet ~700 MB). To fetch them ahead of time:

  ```bash
  python -c "import onnx_asr; onnx_asr.load_model('gigaam-v3-e2e-rnnt', quantization='int8')"
  python -c "import onnx_asr; onnx_asr.load_model('nemo-parakeet-tdt-0.6b-v3', quantization='int8')"
  ```

Measured on an M3 Max, CPU, 140 s of Russian speech in 7 phrases (`bench_asr.py`):

| Engine | Compute | RTF | Peak RAM |
|---|---|---|---|
| whisper | 90.0 s | 0.64 | 2.3 GB |
| gigaam | 4.4 s | 0.031 | 0.7 GB |
| gigaam-ctc | 4.3 s | 0.030 | 0.6 GB |
| parakeet | 4.8 s | 0.034 | 1.6 GB |

To compare engines on your own recording (run it while the recorder is stopped):

```bash
python bench_asr.py projects/myproject/recording_20261007_083740.mp3 --start 60 --dur 300 --ref reference.txt
```

`--ref` is a hand-corrected transcript of the same range; with it the script reports WER/CER. Per-engine transcripts go to `bench_out/`.

## Auto frames

Instead of (or besides) pressing the hotkey, the screen can be captured every second and only the frames worth keeping are stored. Turn it on with `--auto-frames 1`, the **Auto frames** switch before recording, or the **Auto** button while recording.

```bash
python main.py myproject 60 --auto-frames 1
```

How frames are filtered (`autoframes.py`, Level 0, pixels only, ~20 ms per frame):

- a frame becomes a candidate only after the screen has stood still for 1.5 s after a change, so transitions, scrolling in progress, typing and talking heads never qualify;
- regions that keep moving (a webcam picture-in-picture) are masked out; a mostly-moving frame is treated as video and skipped; a still frame with motion and little detail elsewhere is treated as a camera view and skipped;
- a candidate opens a new *scene* if its changed area differs from the current scene by more than 3%, otherwise it extends the scene (or, between 0.5% and 3%, replaces the scene's "last state" image, e.g. a form being filled in);
- going back to a recent slide is recorded as a revisit (`same_as`), a vertically shifted frame is marked `scroll_of`.

**Detect video** (capture popover). When the capture is a whole browser or call window, most of it is static page and the video is one rectangle, so slide changes look tiny and slides get merged. With the video playing, *Detect video* watches the area for ~6 s and finds the player (`video_detect.py`): a decoded video flickers by a level or two even on a still slide while a rendered page is bit-for-bit static, so the flickering blob is the video; it is snapped to the player border if one is visible, otherwise grown to a video aspect ratio and padded. A paused video is found by its border alone. The crop is drawn on the capture preview: drag it to move, drag an edge or corner to resize (or *Set by hand* without detecting); it takes effect on the next frame, even mid-recording. The crop (`frames_crop` in the capture config, fractions of the area) applies to auto frames only; screenshots stay whole; choosing another capture area resets it.

Besides the changed area, a candidate also counts as a new scene when more than half of the slide's *content* changed (a new title on a dark, almost empty slide), and drift is measured from the scene's first state too, so small steps can't add up to swallowing a slide.

Scenes are saved in `projects/<project>/frames/<session>/` (`scenes.json` + JPEGs) and shown in the transcript at the moment they appeared (marked *auto*); clicking a card in the **Frames** tab scrolls the transcript there. The transcript file itself is not changed.

**Hiding.** Every transcript line, screenshot and auto frame has an eye button (on hover). A hidden line stays in place, faded; a hidden screenshot or frame turns grey. Hidden items are kept in `sessions/<session>/visibility.json` and **left out of Beautify**; everything visible goes in, and visible auto frames are given to it as screenshots at their time. Next to the eye, a second button hides **this and the ones like it** in one click (Undo in the notice): for lines, the same words after normalising, or mostly the same character trigrams for longer ones (recognizer hallucinations, repeated phrases, "угу"); for pictures, every screenshot and frame whose CLIP embedding is ≥ 0.88 to it (`similar.py`; the same talking head at different times was ≥ 0.93, different slides ≤ 0.84). Embeddings are cached in `.emb/` next to the images; Level 1 writes them while recording. **Pick** (Frames tab) keeps the N frames with most said about them (pointing phrases like "вот здесь", "as you can see", time on screen, words, novelty) and hides the rest; the eye brings any frame back. From the console:

```bash
python select_frames.py myproject 20261016_120000 -n 10 --apply
```

When a recording stops, the UI asks whether to build the final version (Settings → *Offer to build the final version*); "Not now" leaves the **Beautify** button for later.

To tune thresholds on a recorded talk (and measure recall against hand-made screenshots of it):

```bash
python autoframes.py talk.mp4 --out /tmp/frames [--truth projects/x/screenshots] [--scene-frac 0.03 ...]
```

It writes `index.html` with every scene for a quick look.

**Level 1** (`frames_l1.py`, on by default) runs CLIP ViT-B/32 (~14 ms per candidate on MPS, downloaded once, ~600 MB) on each Level-0 candidate:

- zero-shot class (slide, diagram, table, code, web, document, face, desktop), shown on the frame cards; a frame that is mostly a face, a webcam or a video call is dropped (`p(face) ≥ 0.6`);
- semantic dedup: a candidate with cosine ≥ 0.92 to a recent scene is that scene again (its "last state", or a revisit); 0.85–0.92 is kept but marked `l1_near`, and **Pick** takes only one of such a pair.

On a slide talk, different slides were ≤ 0.84 apart and the same slide later ≥ 0.966. Turn it off with `--no-frames-l1` (console), the *Smart filter* switch in Settings (web UI), or `--no-l1` (offline); if the model can't load, auto frames run on Level 0 alone.

**Text on frames.** New scenes are OCR'd like screenshots (`frame_x.txt`; after Stop the remaining ones are still read). The **Describe** button on a screenshot or frame sends it to a vision model (Settings: provider and model; OpenAI, Gemini, Anthropic or OpenRouter) and saves `<image>.desc.md`, which replaces the OCR text. Before Beautify, the texts of all the session's images go through one more request that drops boilerplate (menus, repeated pages, OCR noise); each part of the transcript then gets the screen notes of its time (`image_notes.py`, cached in `sessions/<sid>/screen_notes.json`).

Planned: a final frame pick by a text LLM over the transcript and the scene list.

## Configuration

Key constants in `main.py`:

| Parameter | Default | Description |
|---|---|---|
| `MODEL_SIZE` | `large-v3-turbo` | Whisper model variant (`--engine whisper`) |
| `DEVICE` | `cpu` | Inference device (`cpu` or `cuda`) |
| `COMPUTE_TYPE` | `int8` | Quantization for faster-whisper |
| `VAD_THRESHOLD` | `0.5` | Speech probability threshold |
| `SILENCE_DURATION_MS` | `1500` | Silence before ending a phrase |
| `MIN_SPEECH_DURATION_MS` | `250` | Minimum speech to transcribe |
| `BEAM_SIZE` | `5` | Whisper beam search width |

## File overview

| File | Purpose |
|---|---|
| `main.py` | Main app: audio capture, VAD, transcription, screenshot integration |
| `asr_engines.py` | Speech recognition engines (Whisper, GigaAM, Parakeet) behind one interface |
| `autoframes.py` | Auto frames: Level-0 triage of the 1 fps capture into scenes; offline mode for videos |
| `video_detect.py` | Find the playing video in a captured window (crop for auto frames) |
| `similar.py` | "Hide this and similar" for pictures (CLIP embeddings, cached) |
| `frames_l1.py` | Auto frames Level 1: CLIP class (drops faces) and semantic dedup |
| `select_frames.py` | Score scenes against the transcript, keep the best N visible (hide the rest) |
| `bench_asr.py` | Compare engines on a recording: speed, memory, WER/CER |
| `screenshot_helper.swift` | Native macOS helper for global hotkeys and screen capture |
| `speaker_id.py` | Speaker embedding (ECAPA-TDNN) and agglomerative clustering; live speaker numbers while recording |
| `voicebank.py` | Voice banks (project and personal): people, voice samples, matching a meeting's speakers to them |
| `voiceid.py` | Names one meeting's speakers from the banks, Teams transcript, notes and Beautify; learns from it |
| `voices.py` | Voice banks from the console: list, identify, export / import `.ushivoices`, evaluate |
| `echo_gate.py` | app + mic: drops the call's audio leaking into the microphone |
| `rediarize.py` | Re-run diarization on saved sessions with different parameters |
| `process_transcript.py` | LLM-based transcript cleanup and HTML generation |
| `server.py` | Web UI server (FastAPI + WebSocket); drives `main.py`, Beautify and chat |
| `web/` | Web UI front end (static HTML/CSS/JS, no build step); `i18n.js`: Russian UI |
| `native_helpers.py` | Picks the screenshot / audio helper for the platform; ffmpeg lookup, UTF-8 stdio, CUDA DLLs |
| `screenshot_helper_win.py` | Windows counterpart of `screenshot_helper` (same CLI and output) |
| `audio_helper_win.py` | Windows counterpart of `audio_helper`: system audio via WASAPI loopback |
| `setup_windows.ps1`, `webui.bat` | Windows setup (venv, PyTorch CUDA/CPU, dependencies) and launcher |
| `app/` | macOS app: Electron shell (`main.js`), build config (`package.json`), icon and entitlements |
| `packaging/` | App builds (macOS and Windows): `build_app.sh`, bundled Python runtime, models, icon |
| `beautify.py` | Full annotated transcript via Claude Code or an LLM API (also a console tool) |
| `image_notes.py` | Screen notes for Beautify: OCR / vision descriptions (Describe) of images, condensed |
| `media_file.py` | Audio/video files as a source: probing, time range, frames from the video |
| `batch.py` | Batch queue (YouTube, `.m3u8`, cURL): download → transcribe → Beautify (also a console tool) |
| `llm_api.py` | Beautify / chat through an LLM API (OpenAI-compatible protocol): providers, several custom endpoints, keys |
| `downloads.py` | Progress of models downloaded on first use |
| `claude_cli.py` | Helpers for headless `claude -p` (stream-json parsing, progress labels) |
| `sessions.py` | Transcript parsing, session listing, settings, notes (corrections, speakers), beautify manifests |
| `external.py` | External transcripts (Teams etc.): parsing, storage, binding to sessions |
| `imports.py` | Import a meeting tool's transcript (`.vtt`, `.srt`, Teams `.docx`/`.txt`) as an ushi transcript |
| `knowledge.py` | Facts, summaries and project knowledge |
| `events.py` | Optional JSON-lines event stream from `main.py --events` |
| `templates/annotated_transcript_style.html` | Default style reference for Beautify |
| `requirements.txt` | Python dependencies (`packaging/requirements-windows*.txt` for Windows) |
