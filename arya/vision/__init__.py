"""
ARYA's eyes and head: the Tapo C201 pan/tilt room camera.

  camera.py    RTSP reader (stream2 for AI, one stream1 frame for "what do you see?"), auto-reconnect
  ptz.py       pan/tilt: pytapo first, ONVIF fallback; rate limit, soft limits, one command at a time
  detectors/   faces (SCRFD + ArcFace, ONNX), persons (YOLOv8n, ONNX), gestures (MediaPipe)
  pid.py       the PID used by tracking
  tracking.py  move -> settle -> measure tracking state machine
  sim.py       simulated pan/tilt camera + target, for tuning and tests without hardware
  presence.py  PRESENT / AWAY with hysteresis
  describe.py  frame -> short spoken description (asks before anything goes to the cloud)
  events.py    typed event bus
  service.py   VisionService: wires it all together in worker threads
  skills.py    the voice commands, plugged into ARYA's turn pipeline

Off unless switched on (ARYA_VISION=1 or "camera on"). Everything runs on this laptop; face embeddings stay in
%LOCALAPPDATA%\\ARYA\\vision\\faces. The only thing that can leave is one still frame for "what do you see?", and
only after a spoken yes.
"""
