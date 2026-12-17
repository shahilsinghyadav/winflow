# Winflow

**Winflow** is a native Windows voice-and-screen computer-use desktop assistant. Speak or type what you want done — Winflow watches your screen, navigates apps through Windows UI Automation (`UIA`) or real OS input (`SendInput`), draws live highlights and answer cards on a transparent multi-monitor overlay, and replies aloud using offline Windows SAPI5 voices, Google AI Studio Gemini TTS, or OpenAI TTS.

<p align="center">
  <img src="docs/images/aurora-overlay.png" alt="Winflow top-center voice waveform overlay, UI element highlight, and floating Answer Card" width="900" />
</p>

---

## Features at a Glance
- **4 Operating Modes**: `Dry-run`, `Background` (UIA without stealing mouse/focus), `Drive` (full foreground mouse & keyboard + always-on voice queue), and `Guide` (read-only visual guidance & floating answer cards).
- **Always-On Drive Voice & Request Queue**: Keeps the microphone continuously open in **Drive** mode, ignores Winflow's own spoken replies (speaker-echo guard), and transcribes & combines any requests spoken mid-task (`"request 1; request 2"`) into one ordered execution batch as soon as the active task finishes.
- **Live Streaming Mode**: Optional real-time audio + 1 fps screen WebSocket streaming (`Gemini Live` / `OpenAI Realtime`) for hands-free back-and-forth conversation.
- **Aurora Voice Overlay & Companion**: Top-center purple-blue-pink waveform capsule with an animated screen-edge aurora glow while listening or responding, visual step callouts, and copyable Markdown **Answer Cards**.
- **Privacy & Safety First**: API keys are stored in **Windows Credential Manager** (never in Git or plain text), `IsPassword` fields are masked, and Private Mode locks capture and actions to a single app.

---

## Setup Guide (Windows 10 / 11)

### 1. Prerequisites
- **Windows 10 or Windows 11** (64-bit)
- **Python 3.11 – 3.13**
- A working microphone (for voice input / Always-On Drive / Live mode)
- An API key for **Google Gemini**, **OpenAI**, **Anthropic**, **OpenRouter**, **DeepSeek**, or **Vercel AI Gateway** — **or** a local vision model via **Ollama** / **LM Studio**

### 2. Clone & Install
```powershell
git clone https://github.com/shahilsinghyadav/winflow.git
cd winflow

# 1. Create and activate/use a local virtual environment
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip

# 2. Install Winflow + runtime + test dependencies
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"

# 3. Optional: install free on-device Speech-to-Text (Parakeet / Whisper / Canary)
.\.venv\Scripts\python.exe -m pip install -e ".[local-stt]"
```

### 3. Launch Winflow
```powershell
# Launch the Winflow system tray app (first launch opens Onboarding)
.\.venv\Scripts\winflow.exe
```

Useful CLI utilities:
```powershell
# Check Python environment, monitors, audio devices, keys, and engine status
.\.venv\Scripts\winflow-cli.exe doctor

# Launch the offline UIA test window (Password Shield & Background actions demo)
.\.venv\Scripts\winflow-cli.exe fixture

# Run the automated test suite
.\.venv\Scripts\python.exe -m pytest tests -v
```

---

## First-Run Configuration
On first launch, the onboarding wizard guides you through setup (or open **Tray Icon → Settings...** anytime):
1. **Models Tab**: Select your AI provider (e.g. **Google Gemini** → `gemini-3.1-flash-lite`, **OpenAI**, **Anthropic**, **OpenRouter**, or local **Ollama** / **LM Studio**) and save your API key in Windows Credential Manager.
2. **Voice Tab**:
   - **Speech-to-Text**: Choose `auto`, `gemini:gemini-3.5-flash-lite`, `openai:gpt-4o-mini-transcribe`, or an offline on-device model (`parakeet:v3`, `whisper:small`, `canary:180m-flash`, `whisper:turbo`, or loopback `whisper-local`).
   - **Spoken Replies (TTS)**: Choose **Windows System Voice (Offline SAPI5)** (free & instant), **Google AI Studio Gemini TTS** (`gemini-2.5-flash-preview-tts`), or **OpenAI Streaming Voice** (`gpt-4o-mini-tts`).
3. **Safety Tab**: Enable **Allow Drive mode (real mouse & keyboard via SendInput)** if you want Winflow to control apps across your desktop with real clicks and shortcuts.

<p align="center">
  <img src="docs/images/settings-voice.png" alt="Winflow Settings Voice configuration panel showing STT backends, SAPI5/cloud TTS, and Continuous Jarvis listening" width="760" />
</p>

---

## How to Use Winflow

### 1. Open the Popover & Give a Task
- Click the glowing **Winflow icon** in your Windows System Tray (or press `Ctrl+Space` from anywhere) to open the quick popover.
- **Type a command** into *"Ask Winflow to do something..."* and press **Enter** / **Go**, or **speak directly**:
  - *"Open Chrome and search for tomorrow's weather"*
  - *"Open Notepad and draft a quick meeting summary"*
  - *"In Settings, point out where Bluetooth devices are"* *(great in **Guide** mode)*
  - *"Scroll down"* / *"Stop"*

<p align="center">
  <img src="docs/images/popover-drive.png" alt="Winflow Tray Popover in Drive mode with active Mic, task progress card, queued requests, and mode switcher" width="440" />
</p>

### 2. Choose an Operating Mode
Switch modes anytime from the segmented bar inside the tray popover:

| Mode | What it does | Best used for |
| :--- | :--- | :--- |
| **Dry-run** | Plans every action and shows target previews on screen **without** clicking or typing. | Testing prompts safely before letting Winflow act. |
| **Background** | Acts inside compliant desktop windows using Windows UI Automation (`Invoke` / `Value` / `Focus`) and `PostMessage` **without** moving your mouse cursor or stealing focus. System hotkeys like `Win` or `Alt+Tab` are blocked here. | Light background automation while you continue working. |
| **Drive** | Uses real OS mouse & keyboard (`SendInput`), activates apps cleanly, clicks buttons, drags/scrolls, and presses any keyboard shortcut (`Ctrl+L`, `Ctrl+T`, `Win`, etc.). Automatically turns on **always-on listening + request queue combining**. | Full hands-free workflows across Chrome, web apps, Explorer, and Office apps. |
| **Guide** | Strictly read-only (`guide` enforced on the client). Answers questions, highlights UI elements with glowing boxes/arrows, and displays copyable **Answer Cards**. | Walkthroughs, UI help, and on-screen Q&A. |
| **Live** | Click **Live** in the popover to stream mic audio + ~1 fps screen frames continuously over Gemini Live / OpenAI Realtime for low-latency conversation + actions. *(Disabled when offline local STT is active.)* | Real-time conversational desktop assistant. |

### 3. Hands-Free Drive Mode (Always-On Mic + Queue Combining)
When **Drive** mode is active (with Safety consent enabled):
- **Always Listening**: Winflow opens the microphone automatically when the session connects — no need to click **Mic** before each command or worry about an 8-second silence timeout.
- **Queued Request Combining**: If Winflow is already busy executing a task and you keep speaking new requests, Winflow captures each phrase (skipping its own TTS output so it never hears itself), shows a `Queued (N): ...` notification, and combines queued phrases in order (`"open chrome; open mail"`) as soon as the active task finishes.
- **Voice Stop**: Say *"stop"* or *"cancel"* anytime to abort the active task and clear the pending queue while keeping Drive always-on listening ready for your next command.
- **Pause / Resume**: Click **Mic** in the popover or press `Ctrl+Space` to pause or resume always-on listening.

### 4. Hotkeys & Emergency Controls
| Action | Shortcut / Trigger | Behavior |
| :--- | :--- | :--- |
| **Voice Input** | Tap `Ctrl+Space` *(customizable in Shortcuts)* | Toggles Drive always-on mic pause/resume; in other modes starts VAD auto-stop listening (or hold `Ctrl+Space` for push-to-talk). |
| **Clear Screen / Stop Speech** | `Esc` (once) | Clears all overlay drawings/cards and stops TTS playback. |
| **Emergency Stop All** | `Esc × 2` (within 1s) or click **Stop** | Immediately aborts the active task, clears queued requests, stops Live/Mic, and releases held modifier keys/buttons. |
| **Physical Takeover** | Move mouse / click / type in **Drive** mode | Immediately pauses automation when physical user input is detected (`Normal` or `Assistive` threshold in **Safety**). |

### 5. Privacy, Secrets & Logs
- **No Secrets in Files**: API keys are stored natively in **Windows Credential Manager** (`Winflow/api_key/*`), never written to repository files or tracked by Git.
- **Private Mode (`Settings → Privacy`)**: Set **Capture scope** to **Private mode (One app only)** to restrict screenshots, UIA queries, and actions strictly to one running application (`PID + start time`), and use **Hide apps from capture** to blackout sensitive windows (e.g., password managers).
- **Local Logs Only**: Activity logs (`logs/`) and session traces (`runs/`) remain local and are gitignored in `.gitignore`.

---

## Repository Structure

```text
winflow/
├── pyproject.toml               # Dependencies, scripts (winflow, winflow-cli), pytest config
├── LICENSE                      # MIT License
├── THIRD_PARTY_NOTICES.md       # Upstream MIT notice
├── docs/images/                 # README UI showcase & settings screenshots
├── src/
│   ├── winflow/
│   │   ├── app.py               # Application lifecycle, tray & session wiring
│   │   ├── cli.py               # `winflow-cli` (gui, doctor, fixture, run)
│   │   ├── config.py            # User settings paths (%APPDATA%\Winflow) & local log helper
│   │   ├── credentials.py       # Windows Credential Manager (CredReadW/CredWriteW) + scrubbing
│   │   ├── audio/               # 24 kHz WASAPI MicRecorder + EnergyVAD, SAPI5/Gemini/OpenAI TTS
│   │   ├── brain/               # BrainSupervisor Job Object manager, WebSocket client, SessionController
│   │   ├── ui/                  # Multi-monitor overlay (voice wave & answer cards), popover, settings, tray
│   │   └── win32/               # Capture, DPI scaling, SendInput, UIA, hooks, app launcher
│   └── freefall/                # Bundled local computer-use runtime server & model adapters
└── tests/                       # Pytest suite covering Win32 backends, protocol, UI, config, and queueing
```

---

## Performance & Local Models
- **Fastest cloud setup**: Use **Live** mode (`gemini-live:gemini-2.5-flash-native-audio-preview-12-2025`, `gemini-live:gemini-3.1-flash-live-preview`, or `gemini-live:gemini-4-live`) for low-latency streaming voice + vision, or combine `gemini-3.1-flash-lite` with local on-device STT (`parakeet:v3` or `whisper:small`) for zero cloud transcription round-trip.
- **Local Vision Models (Ollama / LM Studio)**: Text-only models such as standard Llama 3 cannot interpret screenshots — choose a **Vision-Language Model (VLM)** like `qwen2.5vl:7b` under **Settings → Models**.
