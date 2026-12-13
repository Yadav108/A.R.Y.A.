# ARYA architecture

Written for the Ultron port (`feature/ultron-port`) and updated at its end. The branch is stacked on
`feature/vision` (PR #100, the room camera), which is stacked on `main` at ff0c75c (#104). Sections 1–5 describe
the code as it is on this branch; the line numbers in section 1 are from the Phase 0 survey of `main` and only
approximate now. Section 6 is the phase plan and what came of it; section 7 lists what was skipped or left to do.

## 1. From startup to the first voice command

**Entry points**

- `arya_desktop.py`: what `ARYA.lnk` starts. A supervisor process (`arya/desktop/supervisor.py`) restarts a
  `--child` that runs the tray icon plus the pywebview window (`arya/desktop/app.py`), and the memory guard
  (`arya/desktop/memguard.py`) runs in the watchdog.
- `main.py`: the console route. It runs uvicorn on `arya.server.websocket:app` (loopback only unless `ARYA_HOST`
  is set). The desktop child serves the same app.

**Startup** (`arya/server/websocket.py`, `@app.on_event("startup")`, line 144): it loads Whisper, the embedder,
Piper (with pre-synthesised instant phrases), the knowledge index and the background jobs (proactive, upkeep,
learning, prompt-cache trim). Then it wires the wake engine: `wake_engine.set_callback(on_wake, loop)` and
`wake_engine.start()` (lines 191–205).

**One voice command**

```
mic (sounddevice InputStream callback, 80 ms float32 @16 kHz)
  → queue.put_nowait  (arya/core/hotword.py, HotwordEngine._run)
  → "hotword" thread: openWakeWord melspec+embedding ONNX → trained MLP head hey_arya.npz (+ hey_nj) → score
  → verify thread: Whisper transcribes the ~1.8 s trigger window, it must contain "ARYA"/"NJ"
  → command capture until 0.72 s of silence → Whisper medium (arya/core/stt.py, GPU with CPU fallback)
  → asyncio.run_coroutine_threadsafe(on_wake(text)) onto the server's event loop
  → websocket.on_wake → addressee check (_meant_for_arya, arya/core/addressee.py) → _dispatch → _run_turn
  → llm.stream_with_tools (llm.py:2499) → _turn_pipeline (llm.py:2560)
        1. pending yes/no (policy.take_pending / parse_yes_no)
        2. 13 rule-based "skills", each matches(message) → handle(message): language, modes, quiet, health,
           intercom, remote, activity, clock, webcam, capture, eda, bench, vision (PR #100)
        3. instant regex routes (media, status, timers …)
        4. otherwise the LLM with tools: _tool_pipeline (llm.py:2060) → _execute_tool → _dispatch_tool
  → sentences streamed → websocket._speak_stream (line 950) → tts.speak_sentence (Piper, or edge-tts)
  → WAV bytes to every connected window (desktop app, browser, phone page), which plays them.
```

Push-to-talk and typed text come in over the same WebSocket (binary audio → `stt.transcribe` → `_dispatch`,
websocket.py:1396) and join the same pipeline. The phone (arya/server/phone.py) does the same over HTTP.

## 2. LLM provider, SDK and tools

- Two backends behind one interface, both with **OpenAI-style** messages and tool schemas:
  - `ARYA_MODE=offline` (default): Ollama `qwen2.5:3b` over plain `httpx` (`arya/core/llm_local.py`).
  - `ARYA_MODE=cloud`, or per-turn "ask the cloud": Groq through the `groq` SDK (`AsyncGroq`), model
    `GROQ_MODEL` (default `openai/gpt-oss-120b`), with a circuit breaker that falls back to Ollama.
- **Not Gemini.** Ultron's declarations (`"type": "OBJECT"`, Gemini casing) must be converted to
  `{"type": "function", "function": {"name", "description", "parameters"}}` with lowercase JSON-schema types.
- **Declaration (Phase 1):** one file per tool in `arya/tools/registry/` with a module-level `TOOL` dict
  (name, description, JSON-schema parameters, handler, danger), found at first use by
  `arya/core/tool_registry.discover_tools`. `llm.tool_declarations()` returns them in OpenAI format.
  `registry.ORDER` keeps the 32 original tools in their old order (the order is part of the prompt). New tools
  follow, by file name. Format: `arya/tools/registry/_template.py`. The handlers import the implementations
  from `arya/tools/*.py` lazily.
- **Dispatch:** `llm._dispatch_tool` → `registry.get().call(name, args, context)`. Context (`request`, `remote`,
  `emit_artifact`, `set_spoken`) reaches a handler only if its signature names it. `_execute_tool` wraps it:
  phone block-list, "file the user never named" guard, the policy gate (`arya/core/policy.py`), audit log,
  and exceptions turned into a string for the model. `registry.run()` is the version that never raises.
- **Danger tiers:** each `TOOL` has `"danger"`: safe, reversible (set_clipboard, save_note, media_control,
  cancel_timer, move_file, delete_file) or irreversible (close_app).
- **Asking first (Phase 2):** `policy.needs_confirmation` asks for every irreversible tool, plus delete and
  move (`ALWAYS_CONFIRM`; they can be undone, but a misheard file name is easy to miss), plus the existing
  taint and cloud rules. The parked call waits in `arya/core/confirm.py`. That is one slot, shared with
  ARYA's own yes/no offers, with a 60 s timeout (`ARYA_CONFIRM_TTL_S`), and a new request replaces the old
  one and says so. Only the next user turn answers it: `parse_yes_no` on what was said or typed, or the
  app's Yes/No buttons, which send "yes"/"no". A `confirmed` argument from the model means nothing. On
  "yes", `confirm.run` awaits the parked coroutine; a plain function runs in a worker thread.
- **Undo:** reversible tools call `arya/core/undo.push_undo(label, fn)` after they succeed. Delete restores
  from the Recycle Bin (reads its `$I` records), move moves back, the clipboard gets its old text, a saved
  note is deleted, volume/mute/pause are reversed, and cancelled timers or reminders restart with the time
  they had left. A tidy-up is reversed too (each entry carries its own moves, so an older tidy can still be
  undone; "undo the tidy" uses its entry up). The note's vector goes with the note. The last 20 entries are kept in memory (`ARYA_UNDO_DEPTH`).
  "Undo that" is an instant route in `_turn_pipeline` (no model). The `undo_last` tool covers longer
  phrasings. It is blocked from the phone, like the file tools.
- Some tool selection happens without the model: `_keyword_needs_tool` and the routing eval
  (`arya/eval/routes.yaml`, `python -m arya.eval --routes`) decide whether a turn gets tools at all, because the
  3B model calls tools when it shouldn't if it always sees them.
- **Images:** the local model has none (4 GB GPU). Groq's vision model is used for screen/webcam/room-camera
  pictures, and only after a spoken "yes" for that one picture (`arya/tools/screen.read_with_cloud`).

## 3. Audio capture and threading

- `arya/core/hotword.py` (used when `hey_arya.npz` exists; `arya/core/wakeword.py` is the older Whisper-based
  fallback, `WAKE_ENGINE=whisper`).
- sounddevice **callback** → `queue.put_nowait` into a `queue.Queue(maxsize=256)` (16 kHz mono, 1280-sample
  / 80 ms blocks, already openWakeWord's native size, no resampling) → a **thread** ("hotword") runs detection,
  barge-in "stop" and echo checks. Whisper runs in short-lived threads behind a semaphore (`_STT_GATE`).
- The server is **asyncio** (FastAPI/uvicorn); audio threads hand results over with
  `run_coroutine_threadsafe`. Echo cancellation uses livekit's WebRTC AEC3 with the playback signal as the
  reference (`arya/core/echo.py`).
- States: idle (wake word only) → conversation (follow-ups without the wake word for `CONVERSATION_MINUTES`,
  default 8; "that's all"/"bye" end it sooner) → muted.

## 4. Memory and storage

All local SQLite, path `ARYA_DB_PATH` (default `arya/memory/arya.db`):

- `arya/memory/database.py`: `messages` (chat history), `memory_vectors` (all-MiniLM-L6-v2, 384 × float32
  BLOB, cosine via normalised dot product, top results above 0.40 injected), `message_source` (how each line
  arrived, for trust).
- `arya/memory/learning.py`: learned facts (`memories`, `episodes`) proposed by the model after a
  conversation and checked against evidence; `recall(message)` injects them into the prompt.
- `arya/memory/lessons.py`: turn journal and lessons from ARYA's own mistakes (PR #101).
- `arya/memory/profile.py`: the user profile block in the system prompt.
- Other stores: `bandits.db` (answer-length bandits), notes/tasks/alarms, the knowledge library index,
  audit log (`arya/core/audit.py`). Logs and private data live in `%LOCALAPPDATA%\ARYA`.
- The embedder (`arya/core/embedder.py`, MiniLM on CPU) is **already loaded at startup**, so the memory
  graph uses real sentence embeddings at no extra download or RAM.
- `arya/memory/graph.py` (Phase 4): people, places, projects and things, and how they connect. It is stored
  in `graph.db` next to `arya.db` (SQLite, WAL), with tables `nodes`, `edges` and `embeddings` (384 ×
  float32 BLOB plus the model name; rows from another model are re-embedded on the next recall). The API is
  `remember`, `link`, `recall(query, top_k, depth)` and `forget`. Tools: `remember_fact` (reversible: "undo
  that"), `recall_memory` (asks first in cloud mode) and `forget_memory` (irreversible, so it asks first).
  Each turn in local mode, `_get_semantic_context` adds up to 3 nodes scoring at least
  `ARYA_GRAPH_MIN_SCORE` (0.45), with their links, to the prompt. It never goes to the cloud.
  - Overlap: `profile.py` still catches "remember that …" sentences by rule, and `learning.py` still learns
    from conversations. The graph is filled only by `remember_fact`. Feeding the profile's people and
    projects into the graph is a possible follow-up.

## 5. Camera code

- `main` has the **laptop webcam** only (`arya/tools/webcam.py`, PyAV, "take a photo" / "what do you see").
- **The Tapo C201 is already built in PR #100 (`feature/vision`, open, about 6,600 lines, not merged).** ARYA
  runs from that branch today. Under `arya/vision/`:
  - `camera.py`: RTSP via **PyAV** (TCP, socket timeout), stream2 for analysis and stream1 for one-off stills,
    background thread keeping only the newest frame, exponential reconnect backoff (1 s → 60 s),
    CameraOffline/CameraOnline events.
  - `ptz.py`: pytapo **3.4.43** (`moveMotor` relative degrees, presets, lens privacy) with ONVIF as a fallback,
    wrapped in `SafePTZ` (one move in flight, rate limit, soft limits, integrated position).
  - `describe.py` ("what do you see": cloud after a yes, local Ollama vision model, or off), `presence.py`,
    `tracking.py` (PID follow), gestures, `skills.py` (voice commands), `config.py` (`.env` + `vision.json`).
  - Scripts: `tools/vision_calibrate_ptz.py`, `vision_demo.py`, `vision_enroll_face.py`, `vision_models.py`.
  - Secrets: `TAPO_HOST`, `TAPO_USER`, `TAPO_PASSWORD` (camera account), `TAPO_CLOUD_PASSWORD` in `.env`.
- **Registry tools (Ultron port, Phase 5).** Four thin tools in `arya/tools/registry/` let the model use the same
  camera; they call `VisionService` (never pytapo directly) and answer with the skills' sentences
  (`skills._error_text`) when the camera is off, offline, in privacy mode or not set up. Shared bits live in
  `_camera.py`.
  - `camera_look` (safe): one stream1 still, shown in the app (memory only), then answered with the user's
    question by the local vision model (`VISION_DESCRIBE=ollama`) or by the cloud **after a yes**: the tool
    parks a `screen_vision` request and raises `ConfirmationRequired`, which `_execute_tool` now passes through
    instead of turning it into "Not allowed".
  - `camera_move` (reversible): relative pan/tilt through `SafePTZ`; undo sends the opposite of what was really
    sent after the soft limits.
  - `camera_preset` (safe): go to a saved view; unknown names list the presets there are.
  - `camera_privacy` (reversible): on/off with the same effects as the voice command; undo restores the
    previous mode; turning it **off** always asks first (`policy.needs_confirmation`, with the same `privacy_on`
    parser as the tool), and so does undoing "privacy on": its undo parks the question and `undo_last` passes
    `ConfirmationRequired` through.
  - All four are in `REMOTE_BLOCKED` (the phone can't use the camera, as the voice skills already say) and are
    declared to the model only while a camera is set up: a tool file may give `TOOL["available"]`, a function the
    registry asks each time it builds the declarations.
  - The rule-based voice commands in `skills.py` still answer first for the phrases they know; the tools catch
    the rest ("is the window open? check the camera").
  - `tools/camera_check.py`: settings present, stream2 and stream1 open and give a frame, pan/tilt answers
    (presets, privacy state), and with `--move` a 10° turn and back. Passwords are never printed.

## 6. What the Ultron port changes, phase by phase

Ultron reference: `../ultron-ref` (depth-1 clone, read only).

| Phase | Ultron piece | What ARYA had before | Places that change |
|---|---|---|---|
| 1 Tool registry | `core/action_loader.py` | 32 tools in `llm.TOOLS` plus an if/elif dispatcher; 13 rule-based skills in a separate cascade | **Done** (the 32 LLM tools; now 43 with the later phases): new `arya/core/tool_registry.py`; new `arya/tools/registry/` folder (the name `arya/tools/` is taken by the implementation modules) with one file per tool; `llm.py` `TOOLS` / `_dispatch_tool` / `_execute_tool` (the only users of `TOOLS`); `policy.py` tool sets move into each `TOOL["danger"]` |
| 2 Confirm + undo | `core/confirm.py`, `core/undo.py` | `arya/core/policy.py` already has a code-enforced gate: `ALWAYS_CONFIRM` (delete/move/close), taint-based confirmation after untrusted text, one pending action, 60 s TTL, spoken yes/no parsed by regex (`parse_yes_no`), never by the model. There is no undo stack. `delete_file` already recycles (Win32 `SHFileOperation`) | **Done** (TTL kept at 60 s, see decision 5): `policy.py` (danger tiers, "replaced the earlier request"), new `arya/core/undo.py`, confirm buttons in `arya/static/app.html` / `phone.html` and a websocket message, `undo_last` tool, `files.py` / `media.py` undo hooks, run confirmed actions on a worker |
| 3 Wake word | `core/wake_word.py` (pretrained `hey_jarvis`) | **Done, more fully:** a custom-trained "Hey ARYA" + "Hey NJ" openWakeWord head, Whisper verification, conversation window, barge-in, push-to-talk | **Skipped** (decision 2): nothing changed |
| 4 Memory graph | `memory/cerebro_graph.py` | Vector memory + learned facts, no entity graph | **Done** with MiniLM vectors, own `graph.db` (section 4): new `arya/memory/graph.py` (tables in its own db or `arya.db`), tools `remember_fact` / `recall_memory` / `forget` (irreversible), prompt injection in `llm._system_prompt` next to `learning.recall` |
| 5 Tapo C201 | none | **Done in PR #100** (stream, PTZ, presets, privacy, describe, offline handling) as rule-based voice skills | **Done:** thin registry tools `camera_look` / `camera_move` / `camera_preset` / `camera_privacy` over `arya/vision`, undo for move/privacy, `tools/camera_check.py` (next to the other camera scripts, instead of a new `scripts/` folder); see section 5 |
| 6 Self-written tools | `actions/self_evolution.py` | none | **Done** (approved by the user), off unless `ARYA_SELF_TOOLS=1`: see "Tools ARYA writes" below |

### Tools ARYA writes (Phase 6)

`arya/core/tool_forge.py`, with `propose_tool` / `list_my_tools` / `remove_tool` in the registry; all off unless
`ARYA_SELF_TOOLS=1`.

1. **Asking.** "Make yourself a tool that converts UK shoe sizes to EU" goes straight to `propose_tool`
   (`llm.quick_tool_request`, an instant route like "undo that"), because qwen2.5:3b often can't produce that
   tool call: measured, it returned nothing Ollama could parse. The model can still call `propose_tool`
   itself (name + task only).
2. **Writing.** The code is asked for as plain text (`write_tool`, few-shot prompt) from the model of the current
   mode: local offline, cloud only in cloud mode. Ultron's version has the model put the whole module into the
   tool call's JSON; a 3B can't do that. The reply is parsed leniently (`parse_draft`): inputs are read from how
   the code uses `args`, missing examples get realistic values by input name.
3. **Checks** (`check_code`, on the syntax tree): `def <name>(args) -> str`; imports only from
   `ALLOWED_MODULES` (maths, dates, text, collections; no `typing`, whose `get_type_hints` evaluates text); no
   names or attributes starting with `_`, no `eval`/`exec`/`open`/`getattr`/`type`/`.format` and the
   frame/code attributes; no text containing `__`; no module reached through an allowed one unless it's allowed
   too; nothing runs at import except definitions. A failed check or test goes back to the writer once.
4. **Testing** in `<data>/tools/_pending/`: each example runs in a new `python -I -S` process
   (`_forge_runner.py`, standalone): builtins without the banned names, an `__import__` that only admits the
   allowed modules, a timeout (`ARYA_SELF_TOOLS_TIMEOUT_S`, 10 s) and a memory cap (`ARYA_SELF_TOOLS_MEM_MB`,
   256: psutil watches it on Windows, `resource` limits on Linux), print() swallowed, ~4 KB answer cap.
5. **Approval.** The code is shown in the app (new `code` visual type) and ARYA asks, giving one test result so a
   wrong formula is visible. Only the user's yes (`policy.offer(..., run=...)`, the Phase 2 slot) moves it to
   `<data>/tools/approved/` and registers it (`ToolRegistry.add`) as a safe tool; "undo that" removes it.
   `remove_tool` moves it to `_removed/` (undo brings it back). Built-in tools can't be replaced or removed, and an approved tool isn't replaced by a new one with the same
   name (remove it first), so undo never loses a version. A yes from the phone is refused for offers that carry
   their own `run`, like this one, just as `_execute_tool` refuses blocked tools from the phone.
6. **Running.** Every call runs out of process the same way, after checking the file still has the approved
   SHA-256 and still passes the checks; startup loads approved tools the same way (`registry.get()` ->
   `load_approved`). In offline mode a message that names what one of these tools does offers tools
   (`mentions_own_tool`).
7. **Logging.** `self_tool_proposed` / `_refused` / `_approved` / `_removed` / `_restored` in the action log,
   and "SelfTools:" lines in arya.log.

`<data>` is `ARYA_DATA_DIR` or `%LOCALAPPDATA%\ARYA`, never the git checkout. Propose/remove are blocked from the
phone. Honest limits: a syntax-tree check is not a proof of safety (hence the separate process and the yes);
and with qwen2.5:3b the code is often wrong (shoe sizes came out as "-4" in testing), and the model sometimes
answers from its own head instead of calling the new tool. Cloud mode writes better code.

### Decisions taken before Phase 1

1. **Base branch:** stacked on `feature/vision`, so PR #100 has to be merged first (or together).
2. **Phase 3 skipped, Phase 5 shrunk** to registry tools over `arya/vision`: ARYA's trained wake word already
   does more than Ultron's stock `hey_jarvis`, and the camera itself was already built.
3. **Phase 4 vectors:** MiniLM (384 float32), already loaded at startup, instead of a hashing vectorizer.
4. **Phase 1 scope:** the 32 LLM tools only. The 13 rule-based skills stay as they are.
5. **Confirmation TTL:** kept at 60 s for everything (`ARYA_CONFIRM_TTL_S`); delete and move keep asking too.

### Conventions to follow

- Configuration: environment variables from `.env` (`python-dotenv`), documented in `.env.example`
  (`.env` is git-ignored); `vision.json` for tunables.
- Logging: most of ARYA uses `print`, redirected to `%LOCALAPPDATA%\ARYA\logs\arya.log` by the desktop app;
  `arya/vision` and `arya/server/security.py` use `logging`. New modules use `logging.getLogger("arya.<name>")`.
- `requirements.txt` mostly has no version bounds; new entries get them.
- Tests: `pytest` (`pytest.ini`; 2168 passed, 2 skipped at the end of the port) plus `python -m arya.eval`
  (golden, 87 questions, 79/87 at the end of the port; routing 172/172; `--routes`, `--dialogues`,
  `--lessons`). The full run needs ARYA stopped (RAM).
- Windows is the main target (pywin32, winrt OCR, Win32 recycle bin). Linux paths need platform checks.
- No new dependencies were needed for the port (the sandbox uses `psutil`, already required, on Windows and the
  standard `resource` module on Linux).

## 7. Skipped and left to do

**Skipped, by decision**

- Phase 3 (wake word): ARYA's trained "Hey ARYA" model with Whisper verification already does more.
- Everything the task excluded: `ui.py`, avatars, visemes, the task animator, the persona prompt, drone swarm,
  airspace sentinel, network scanners and every action not named.
- The 13 rule-based skills stay outside the registry (different interface, no model involved).

**Left to do**

- No undo for next/previous track and Pomodoro; undo is in memory only, so a restart clears it.
- Recycle Bin restore is Windows-only: on Linux undo of a delete says it can't.
- Camera undo turns back by the same relative amount, so it can drift a degree or two; going to a preset has no
  undo (the camera doesn't report where it was).
- The camera tools and `tools/camera_check.py` are tested with fakes only, not against the real C201.
  `camera_check.py` sits in `tools/` with the other camera scripts, not in a new `scripts/` folder.
- Memory graph: only `remember_fact` fills it. Feeding the profile's people and projects and what
  `learning.py` learns into the graph would make it useful sooner.
- Tools ARYA writes: the syntax-tree check is not a proof of safety, the Windows memory cap is a polling watch
  rather than a hard limit, and qwen2.5:3b often writes wrong code or doesn't call the new tool. Not tried in
  cloud mode yet (it needs a cloud call).
- `pytest` and the eval can't run while ARYA runs on a 6 GB machine.
