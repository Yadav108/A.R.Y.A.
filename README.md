# ARYA — Voice Assistant

A local voice assistant built for a Mechatronics engineering student.  
Speak into your browser, get a spoken response back — with tool support for weather, system info, notes, study aids, timers, and more.

---

## How It Works

```
Browser mic  →  WebSocket  →  Intent classifier (llama-3.1-8b-instant)
                                    │
                          ┌─────────┴──────────┐
                       casual chat           needs a tool
                          │                     │
                    stream tokens       llama-3.3-70b-versatile
                          │               (tool call + result)
                          └─────────┬──────────┘
                               edge-tts TTS
                                    │
                             MP3 audio → browser
```

1. Your speech is transcribed by the browser's Web Speech API.
2. A fast 8B model decides whether the message needs a tool or is just conversation.
3. **Casual chat** streams token-by-token back to the browser.
4. **Tool requests** go to the 70B model, which picks and calls the right tool, then the result is summarised and spoken.
5. Responses are synthesised sentence-by-sentence with Microsoft Edge TTS and played as a sequential audio queue.

All conversation history and notes are stored locally in a SQLite database.

---

## Features

### Conversation
- Streaming responses with live audio playback
- 20-message conversation history (persisted in SQLite)
- Push-to-talk interface in the browser
- Learns from its own mistakes: a correction or "it didn't work" becomes a lesson, checked against the routing
  benchmark and retired automatically if it misfires (`arya/memory/lessons.py`; "what have you learned from your
  mistakes?", "when I say NICOS I mean …", `python -m arya.eval --lessons`)
- Stop button when memory runs out: ARYA can't hear "stop" then, so the watchdog shows a small panel that silences
  ARYA and unloads the language model, or restarts ARYA (`arya/desktop/memguard.py`)

### Tools

| Category | Tools |
|---|---|
| **Weather** | Current conditions via Open-Meteo (no API key needed) |
| **System** | CPU usage, RAM usage, battery level |
| **OS** | Open apps, open URLs, search for files, run read-only terminal commands |
| **Files & apps** | List folders, read text files, move/rename files, delete to the Recycle Bin, close apps (with spoken confirmation) |
| **Productivity** | Set timers, start Pomodoro sessions (25 min focus / 5 min break), read/write clipboard |
| **Knowledge** | Calculator, Wikipedia summaries |
| **Notes** | Save, retrieve, search, and tag notes (stored in SQLite) |
| **Study** | Explain concepts (simple / technical / exam mode), formula lookup, flashcard quizzes |
| **Daily briefing** | Time, weather, recent notes, and system status in one summary |
| **Undo** | "Undo that" steps back through ARYA's own changes (delete, move, clipboard, notes, volume, timers, camera, memory) |
| **Memory graph** | Remember, recall and forget people, places and projects and how they connect |
| **Room camera** | Look, turn, go to a saved view, privacy on/off (only while a Tapo camera is set up) |
| **Own tools** | "Make yourself a tool that …": ARYA writes a small tool, tests it, and adds it only after your yes (off by default) |

All model tools live one per file in `arya/tools/registry/`; see [Tools, asking first and undo](#tools-asking-first-and-undo).

---

## Stack

| Layer | Technology |
|---|---|
| LLM | Local [Ollama](https://ollama.com) `qwen2.5:3b` by default (offline); [Groq](https://groq.com) `gpt-oss` only on request |
| Backend | FastAPI + Uvicorn, WebSocket |
| TTS | [Piper](https://github.com/OHF-Voice/piper1-gpl) — `en_GB-jenny_dioco-medium`, local (optional: `edge-tts`) |
| Database | SQLite (via `sqlite3` stdlib) |
| Weather | [Open-Meteo](https://open-meteo.com) — free, no key |
| Frontend | Vanilla HTML/JS — Web Speech API, AudioContext |
| OS integration | `pywin32`, `psutil`, `pyperclip` |

---

## Requirements

- Python 3.11+
- A [Groq API key](https://console.groq.com) (free tier available)
- Windows (for `pywin32`, `os.startfile`, clipboard tools)
- Chrome or Edge (Web Speech API for voice input)

---

## Setup

**1. Clone and create a virtual environment**
```bash
git clone <repo-url>
cd ARYA
python -m venv .venv
.venv\Scripts\activate
```

**2. Install dependencies**
```bash
pip install -r requirements.txt
```

**3. Configure environment**

Create a `.env` file in the project root:
```env
GROQ_API_KEY=your_groq_api_key_here   # optional — only for "ask the cloud, …"

# Used for the daily briefing weather pull
DEFAULT_CITY=Berlin
DEFAULT_LAT=52.52
DEFAULT_LON=13.405

# Optional
USER_NAME=Aryan                    # ARYA addresses you by name
GROQ_MODEL=openai/gpt-oss-120b     # tool-calling model
GROQ_FAST_MODEL=openai/gpt-oss-20b # intent, chat, follow-ups
AUDIO_OUTPUT=local                 # local = PC speakers (hands-free); browser = play in the tab
WAKE_ACCURATE_COMMANDS=1           # re-transcribe commands with Whisper (0 to save RAM)
WHISPER_MODEL=medium               # speech model: medium (default) | small (about half the memory) | base | tiny
GROQ_VISION_MODEL=qwen/qwen3.8-27b  # reads handwritten solution pages (only after you say yes)
ARYA_CLOUD_OFFER=1                 # offer the cloud for derivations / hard problems (asks first); 0 = never
ARYA_MODE=offline                  # offline (default) = local brain; cloud = Groq first
OLLAMA_MODEL=qwen2.5:3b            # local brain
TTS_ENGINE=piper                   # piper (local, default) | edge (online Microsoft voice)
PIPER_VOICE=en_GB-jenny_dioco-medium
```

**Hands-free use:** run `python main.py` and just talk — no browser tab needed.
Say "Hey ARYA, …" (or just "ARYA" and wait for "Yes?"). Once woken, the conversation stays open:
just keep talking, no wake word needed, until 8 minutes after the last exchange
(`CONVERSATION_MINUTES=5` to change it). Say "Hey ARYA, stop" to interrupt; "that's all", "thanks" or "bye" to end.

**Smart listening.** During a conversation ARYA checks whether each sentence was actually meant for
it before answering — so a phone call, someone else in the room or a video doesn't get a reply.
Clear cases are decided instantly (its name, a yes/no it's waiting for, "stop"/"thanks", commands;
speech that opens with someone else's name — "Mom, …", "Sarah, …" — is ignored); everything else is
judged by the local model from the conversation so far (~0.5 s, always on the laptop — other people's
speech never goes to the cloud). Ignored speech isn't answered, saved or logged (only that something
was ignored), and doesn't keep the conversation open; three in a row end it. The app shows
"Heard — not for me" with an **It was for you** button. Switch it off in the app or tray
(`ARYA_SMART_LISTENING=0`). "Hey ARYA, …" commands and typed messages are never filtered.

**Wake word ("Hey ARYA").** ARYA uses a dedicated keyword-spotting model (openWakeWord
features + a small classifier trained for "Hey ARYA") instead of transcribing everything it hears.
Every detection is double-checked: the audio that triggered it is transcribed and must
actually contain "ARYA", so sound-alikes ("I am", "Iron the shirt…") are dropped silently.
A synthetic-voice model ships in `arya/models/wakeword/`. To tune it to *your* voice and mic
(strongly recommended, ~2 minutes):
```bash
.venv\Scripts\python.exe tools\record_wakeword.py   # say "Hey ARYA" 12x, talk normally, stay quiet
.venv\Scripts\python.exe tools\train_wakeword.py    # retrain (re-uses cached TTS clips)
```
Your recordings stay local (`arya/models/wakeword/user_samples/`, git-ignored).
Tuning: `WAKE_THRESHOLD=0.6` (higher = fewer false triggers, lower = more sensitive);
`WAKE_VERIFY=0` skips the double-check (faster, more false wakes);
`WAKE_ENGINE=whisper` switches back to the old Whisper-based detection.

**Offline by default (privacy).** ARYA's brain and voice run on this laptop:
```bash
winget install Ollama.Ollama
ollama pull qwen2.5:3b
.venv\Scripts\python.exe -m piper.download_voices --download-dir arya/models/tts en_GB-jenny_dioco-medium
```
Nothing you say leaves the machine — except when you explicitly ask, e.g. *"Ask the cloud,
explain the Navier–Stokes equations"*: then **only that one question** goes to Groq (no history,
memories, name or location), and the next request is local again. Weather and Wikipedia
lookups send only the city / search term. Volume and media commands ("volume up", "skip this
song") run instantly without any model. `ARYA_MODE=cloud` restores the old Groq-first behaviour.

**4. Run**
```bash
python main.py
```

Then open **http://localhost:8000** in Chrome or Edge.

**Desktop app (recommended for daily use)** — ARYA's own window, no browser or console:
```bash
.venv\Scripts\python.exe arya_desktop.py --install-shortcuts   # once: "ARYA" on the Desktop + Start menu
```
Then just double-click **ARYA** on your Desktop. The window shows ARYA's living orb (its colour
and motion follow what ARYA is doing), the conversation as it happens, **Yes / No buttons** when ARYA
asks before deleting/moving/closing something, the **microphone** switch and **Offline / Cloud**
privacy switch, which brain/voice/security is active, and **recent actions** from the local action
log. Type to ARYA, hold the mic button to talk, or just say "Hey ARYA". Everything is served by ARYA
itself on this laptop — no web fonts, CDNs or trackers.

Closing the window keeps ARYA listening in the **system tray** (Windows 11 may tuck the orb icon
behind the **^** arrow — drag it onto the taskbar). Tray colours: indigo = ready, green = listening,
amber = thinking, blue = speaking, teal = in conversation, red = muted. Right-click for: open ARYA,
mute, privacy mode, status overlay (a small card above the taskbar while the window is closed),
**start with Windows** (starts quietly in the tray), the action log, quit. Opening the shortcut again
brings the window back; only one ARYA ever runs. Logs: `%LOCALAPPDATA%\ARYA\logs\arya.log`.
The previous browser page is still at `http://localhost:8000/classic`.

**Security.** ARYA can run commands and read your clipboard, so it only obeys this computer:
- The server listens on `127.0.0.1` only — nothing else on your network can connect.
- Every WebSocket needs a secret token, generated once into `%LOCALAPPDATA%\ARYA\token`
  (outside the repo). The page gets it automatically when opened on this machine; other
  scripts read the file and connect to `ws://127.0.0.1:8000/ws?token=...` (see `test_ws.py`).
- Requests with a foreign `Host` header (DNS rebinding) or from other websites (`Origin`) are refused.
- Every action ARYA takes and every connection attempt is logged locally to
  `%LOCALAPPDATA%\ARYA\logs\actions.log` (tool + arguments, free text redacted; no conversation text).
- LAN access is opt-in: `ARYA_HOST=0.0.0.0 ARYA_ALLOWED_HOSTS=<your-pc-ip>`, then open
  `http://<your-pc-ip>:8000/#token=<token>` on the other device. Delete the token file to rotate it.

**Laptop access — what ARYA may do, and when it asks first** (`arya/core/policy.py`):
- **Asks for a spoken "yes" first:** deleting a file (always to the Recycle Bin, never permanent),
  moving/renaming a file (never overwrites), closing an app (asks its windows to close like
  clicking ✕ — never force-kills; Windows processes and ARYA itself are refused).
  *"Move report.pdf in Downloads to the Recycle Bin? Say yes or no."* → "yes" / "no". The question
  expires after 60 s; changing the subject cancels it.
- **Injection guard:** once a request has read text someone else could have written (clipboard,
  files, folder listings, command output, Wikipedia, notes), anything with a side effect — opening
  a URL, running a command, copying to the clipboard, opening an app — needs a "yes" too, and ARYA
  tells you where the instruction came from. Tool output is marked as data, never instructions.
- **Folder sandbox:** file tools and `type`/`dir`/`tree` only reach your user folder (add more with
  `ARYA_ALLOWED_DIRS`). AppData, hidden folders (`.ssh`, `.aws`…) and secret files (`.env`, keys,
  certificates, password databases) are always off limits.
- **Honesty guard:** if the model claims it deleted/moved/opened something that didn't actually run,
  the sentence is replaced — ARYA never says it did something it didn't.
- In `ARYA_MODE=cloud`, reading private data (clipboard, files, notes) also asks first, because tool
  results would be sent to Groq. Every confirmation, approval, refusal and block is in the action log.

---

## Tools, asking first and undo

Parts of this design are adapted from [Ultron](https://github.com/AbuZar-Ansarii/Ultron) by AbuZar-Ansarii (MIT
per its README); the files concerned say so in their header. Details: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

**One file per tool.** Each tool the model can call is a file in `arya/tools/registry/` with a `TOOL` dict: name,
description, JSON-schema parameters, handler and a danger level (`safe`, `reversible`, `irreversible`). They are
found at startup; to add one, copy `_template.py`. A tool can also give `available` (a function) to be offered
only when it can work, as the camera tools do.

**Asking first.** Irreversible tools, deleting and moving files, and turning camera privacy off always ask
"… Say yes or no." The question waits `ARYA_CONFIRM_TTL_S` seconds (60) and only your next words or the app's
Yes/No buttons answer it, never the model.

**Undo.** "Undo that" (or "undo the last thing you did") reverses ARYA's last change: a deleted file comes back
from the Recycle Bin, a moved file moves back, the clipboard, a saved note, volume/mute/pause, a cancelled timer,
a camera turn or privacy switch, a remembered fact, a tool it added. ARYA keeps the last `ARYA_UNDO_DEPTH` (20)
changes in memory; a restart clears them.

**Memory graph.** "Remember that Sara works on the robot arm project", "what do you know about Sara?", "forget
Sara". People, places, projects and things are stored with their links in `graph.db` next to `arya.db`, with
MiniLM vectors. In offline mode up to 3 matching entries (score at least `ARYA_GRAPH_MIN_SCORE`, 0.45) go into
the prompt; the graph never goes to the cloud. Forgetting asks first.

**Camera tools.** With a Tapo camera set up (see [Room camera](#room-camera-tapo-c201-eyes-and-a-head)) the model
also gets `camera_look`, `camera_move`, `camera_preset` and `camera_privacy`, for things the voice commands don't
cover ("is the window open? check the camera"). Without a camera they aren't offered at all. The phone can't use
them.

**Tools ARYA writes for itself (off by default).** With `ARYA_SELF_TOOLS=1`, say "make yourself a tool that
converts UK shoe sizes to EU". ARYA writes a small Python function, checks it (only maths, date and text modules;
no files, network, `eval` or imports outside a short list), runs its examples in a separate process with a time
and memory limit, shows the code in the app with one test result and asks whether to add it. Only "yes" adds it.
"What tools have you made?" lists them, "remove the shoe size tool" removes one (undo brings it back).

```env
ARYA_SELF_TOOLS=1               # default 0
ARYA_SELF_TOOLS_TIMEOUT_S=10    # longest one run may take
ARYA_SELF_TOOLS_MEM_MB=256      # memory limit for that run
```

Tools live in `%LOCALAPPDATA%\ARYA\tools\` (`_pending`, `approved`, `_removed`), never in the repo. Read the code
before saying yes: with the local 3B model the code is often wrong (a shoe-size tool returned "-4" in testing),
and the model sometimes answers from its own head instead of using the new tool. Cloud mode writes better code.
The checks are not a proof of safety, which is why each run is a separate process and nothing is added
without your yes.

---

## Usage

- **Hold the button** and speak. Release when done.
- ARYA responds in text (shown in the textarea) and audio (played automatically).
- The status line shows: `Ready → Listening → Thinking → Speaking`.

### Example prompts

```
What is the weather in Munich?
Open Spotify
Set a timer for 10 minutes
Start a pomodoro session for control theory
Explain PID controllers simply
What is the formula for transfer functions?
Quiz me on 5 questions on state space
Take a note: review Laplace transforms before Thursday
What's in my clipboard?
Morning briefing
When I say NICOS I mean the neutron instrument control system
What have you learned from your mistakes?
```

---

## Room camera (Tapo C201): eyes and a head

ARYA can use a TP-Link Tapo C201 pan/tilt camera to recognise who's in the room, greet you, follow you, read
gestures and describe what it sees. It's **off unless you switch it on**, and everything runs on the laptop. The
only thing that can ever leave is a single still for "what do you see?", and only after you say yes. Face
data is stored as embeddings (numbers, never pictures) in `%LOCALAPPDATA%\ARYA\vision\faces\`.

### Setup

1. **Wi-Fi.** The C201 only does 2.4 GHz. The laptop must be on the same network (same subnet) as the camera.
   A separate 2.4 GHz SSID or guest network often lands on a different subnet (e.g. 192.168.0.x while the
   laptop is on 192.168.2.x), and then ARYA can't reach it.
2. **Camera Account.** Tapo app → camera → ⚙ → Advanced Settings → Camera Account: create a username and
   password. They're used for RTSP (`rtsp://user:pass@IP:554/stream1` / `stream2`) and ONVIF (port 2020).
3. **IP address.** Tapo app → camera → ⚙ → Device Info, or your router's client list. Give it a fixed (reserved)
   address in the router so it doesn't change.
4. **`.env`** (see `.env.example`):
   ```env
   TAPO_HOST=192.168.2.50
   TAPO_USER=...            # Camera Account
   TAPO_PASSWORD=...
   TAPO_CLOUD_PASSWORD=...  # your TP-Link account password: needed for pan/tilt, presets and privacy mode
   ARYA_VISION=1            # or say "camera on"
   ```
5. **Models** (~37 MB, git-ignored): `.venv\Scripts\python.exe tools\vision_models.py` downloads the face
   and gesture models. YOLOv8n (people) has to be exported once; the steps are in that file's docstring.
6. Check it: `.venv\Scripts\python.exe tools\camera_check.py` (with ARYA stopped) tests the settings, both
   streams and pan/tilt, and says what to fix ([OK]/[FAIL] lines, passwords never printed); `--move` also turns
   the camera 10° right and back. `tools\vision_demo.py` shows the stream with boxes, names and FPS. Arrows
   pan/tilt.

### Faces

Say **"remember my face"** while alone in view, 1–3 m away, turning your head a little. "Remember Sara's face" /
"forget Sara's face" handle other people. Or use `tools\vision_enroll_face.py --name Aryan`
(`--photos <folder>` enrols from pictures; `--list`, `--forget`). Known people are greeted once per 30 minutes.
An unknown face seen for a few seconds sends a notification to the app and phone, never spoken, and never
while nobody is enrolled.

### Voice commands

| Say | What happens |
|---|---|
| "camera on" / "camera off" | start / stop the room camera (remembered across restarts) |
| "look left" / "look up 20 degrees" / "pan right a bit" | pan/tilt (30° by default, "a bit" = 10°) |
| "save this view as door" / "look at the door" | presets |
| "go home" / "calibrate camera" | home position / full motor recalibration |
| "look at me" | centre on you once, then stay still |
| "track me" / "follow me" / "track Sara" / "stop tracking" | follow a person; any spoken move also stops it |
| "who's there?" / "is anyone home?" / "is Sara here?" | from the latest detections |
| "what do you see?" / "describe the room" | one 1080p still, shown in the app; described by the cloud after you say yes (or a local model with `VISION_DESCRIBE=ollama`) |
| "remember my face" / "forget Sara's face" | enrolment |
| "camera privacy on/off", "cover the camera" | lens mask on, stream closed, nothing processed (remembered). Plain "privacy on" while the camera runs also switches ARYA to offline mode |
| "camera status" | online/offline, FPS, who's present, missing models |
| 👍 / ✋ | thumbs up = "yes" to a pending question; open palm = stop talking and stop tracking |

Anything else about the camera ("is the window open? check the camera", "turn the camera a little left") goes to
the model, which has the camera tools (see [Tools, asking first and undo](#tools-asking-first-and-undo)).
"Undo that" turns the camera back or restores privacy mode. Turning privacy off by any route other than the
voice command asks first, including "undo that" after privacy was switched on.

From the phone only "camera status", "who's there?" and "camera privacy on" work; everything else is refused.
While the room camera is off, "what do you see?" and "look at me" go to the laptop webcam as before.

### Tracking: calibration and tuning

Tracking uses a **move → settle → measure** loop, not a continuous controller. pytapo's moves are relative steps
that take time, commands sent mid-move can be ignored, and RTSP frames are 0.5–1.5 s old. One step is sent, then
frames are ignored until the motor has stopped *and* the stream has caught up, then it measures again.

1. **Calibrate (required once, again if the camera moves):**
   `tools\vision_calibrate_ptz.py --marker marker.png`. Print the marker (≥ 12 cm) and put it on a wall 2–4 m
   away near the centre of the view. Then run `tools\vision_calibrate_ptz.py` with ARYA stopped. It measures
   degrees per pixel (linear fit of ±5/10/20° moves), the motor direction, latency and move time, and saves them
   to `%LOCALAPPDATA%\ARYA\vision\vision.json`. Until it has run, "track me" says it needs calibrating.
2. **Starting gains** (from the simulator, see below): `kp 0.7, kd 0.05, ki 0`, deadzone 0.08, steps 1.5–25°.
   If following someone who walks lags behind, set `ki 0.1`.
3. **Tune:** every tracking run writes a CSV to `%LOCALAPPDATA%\ARYA\vision\logs\`.
   `tools\vision_plot_tracking.py` plots the newest one. Edit `vision.json` (`"tracking": {"kp": 0.6}`); it
   reloads without a restart. `tools\vision_demo.py --sim` runs the same controller against a simulated camera,
   with `--latency`, `--speed`, `--kp/--ki/--kd`.

![Simulated tracking](docs/vision/tracking_sim.png)

*Simulator, 1 s latency, noisy detections, calibration deliberately 15 % off.* A person standing 35° off-centre
is centred in two moves with no overshoot for all three gain sets. Following someone walking at 4°/s, the
default lags 7–13°; Ki 0.1 roughly halves that. Without counting the latency in the settle time, the same
controller overshot by ~20° and kept correcting, which is why it assumes 1 s until calibration measures it.

### Troubleshooting

- **"My camera is offline" / nothing in the demo.** Check `ping <TAPO_HOST>` and that the laptop is on the same
  subnet. RTSP needs the *Camera Account* (not your TP-Link login). A 401 in the log means wrong
  `TAPO_USER`/`TAPO_PASSWORD`. ARYA retries with backoff (1 s … 60 s) and keeps working meanwhile.
- **Pan/tilt or privacy don't work but video does.** pytapo needs `TAPO_CLOUD_PASSWORD`. Newer Tapo firmware
  may also need *Third-Party Compatibility* switched on in the app (Me → Tapo Lab). `VISION_PTZ=onvif` moves
  the camera via ONVIF instead, but can't cover the lens.
- **High latency.** Wi-Fi signal is the usual cause: move the router or camera closer. The calibration prints the
  measured latency; settling always waits at least move time + latency.
- **Oscillation (steps alternate left/right).** Settling is too short for the real latency: re-run calibration, or
  raise `settle_s`. **Overshoot:** lower `kp`. **Slow to centre:** raise `kp` (stay below ~0.9).
- **Low FPS.** `camera status` reports it. Lower `VISION_FPS`, or raise `faces_every` / `gestures_every` in
  `vision.json`. Measured on the Ryzen 7 5800H CPU: ~16 FPS with one person in view, ~11 with six. The models
  use ~145 MB of RAM.

---

## Tests & quality benchmark

```bash
pip install -r requirements-dev.txt
pytest                        # all tests (incl. tests/vision, no camera needed), no microphone/GPU needed; uses throwaway data
python -m arya.eval           # 87 golden questions through ARYA's real answer pipeline, plus the routing check
python -m arya.eval --tag control -v     # one topic, printing every answer
```

Stop ARYA first (`ollama stop qwen2.5:3b` too) on a machine with little RAM: the full run loads the same
models. On the `feature/ultron-port` branch: 2168 passed, 2 skipped; eval 79/87, routing 172/172.

The benchmark (`arya/eval/golden.yaml`) checks each answer for required facts, known wrong
claims, raw LaTeX and length, uses your real course library but never your conversation history,
and compares every run with the previous one. See `PLAN.md` for the roadmap.

---

## Project Structure

```
ARYA/
├── main.py                   # Entry point (uvicorn)
├── requirements.txt
├── .env                      # Not committed — see Setup
│
└── arya/
    ├── core/
    │   ├── llm.py            # LLM logic, tool dispatch, streaming
    │   ├── tool_registry.py  # finds the one-file tools, calls them
    │   ├── policy.py         # what asks first, what the phone may do
    │   ├── confirm.py        # the one pending yes/no question
    │   ├── undo.py           # "undo that"
    │   ├── tool_forge.py     # tools ARYA writes: checks, sandboxed runs, approval
    │   └── tts.py            # Piper (local) / edge-tts synthesis
    ├── memory/
    │   ├── database.py       # Conversation history (SQLite)
    │   ├── graph.py          # memory graph (graph.db)
    │   └── arya.db           # Auto-created on first run
    ├── server/
    │   └── websocket.py      # FastAPI app + WebSocket handler
    ├── static/
    │   └── index.html        # Browser UI
    ├── vision/               # room camera (Tapo C201)
    └── tools/
        ├── registry/         # one file per model tool (TOOL dict); _template.py to start a new one
        ├── weather.py        # Open-Meteo
        ├── os_tools.py       # App/URL/file/command
        ├── productivity.py   # Timers, Pomodoro, clipboard
        ├── knowledge.py      # Calculator, Wikipedia
        ├── notes.py          # Notes CRUD (SQLite)
        ├── study.py          # Explain, formula, quiz
        └── system_info.py    # CPU, RAM, battery
```

---

## Known Limitations

- Voice input requires **Chrome or Edge** (Web Speech API is not supported in Firefox).
- The `run_command` tool executes real Windows shell commands — use with caution.
- Only one tool call is made per message (parallel tool calls are disabled).
- Groq free-tier has rate limits; heavy use may hit daily token caps.
- Room camera: tracking follows people moving up to ~5°/s (slow walking at a few metres); faster, it reports
  the target lost and holds. Pan/tilt sign, field of view and latency must be calibrated per camera.
- The InsightFace face models are licensed for non-commercial use, YOLOv8 is AGPL-3.0: fine for a personal
  assistant, not for a product.
- Undo lives in memory only (a restart clears it). Restoring a deleted file from the Recycle Bin is Windows-only;
  next/previous track and Pomodoro have no undo. Camera undo turns back by the same amount, so it can drift by
  a degree or two; going to a preset has no undo.
- Tools ARYA writes can only do maths, dates and text, and with the local model they are often wrong: check
  the test result it reads out.
