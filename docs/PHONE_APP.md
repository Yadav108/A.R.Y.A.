# ARYA on your phone (Android app)

Reminders, timers, alarms, calendar and meeting heads-ups, the morning briefing and the evening wrap-up arrive on
your phone as real notifications, even with the app closed, and you can talk to ARYA from the phone anywhere.

## 1. Tailscale (once, ~5 minutes): reach the laptop from anywhere

Tailscale makes a private, encrypted network between your own devices. Nothing is opened to the internet.

1. Laptop: install from <https://tailscale.com/download/windows>, sign in.
2. Phone: install **Tailscale** from the Play Store, sign in **with the same account**, switch it on.
3. Both now have a `100.x.y.z` address. ARYA notices within two minutes and listens on it too.

Without Tailscale the app still works, on your home Wi-Fi only.

## 2. The app

1. Open the latest **Android APK** run under the repository's *Actions* tab, download `ARYA-phone-N` and
   unzip it; copy the `.apk` to the phone (or open the run on the phone).
2. Install it (Android asks to allow installing from this source once).
3. On the laptop say **"connect my phone"**: a QR code opens.
4. In the app: **Scan the QR code**. Allow notifications, and allow it to run in the background
   (battery optimisation off), or Android may delay reminders.

That's it: a quiet "Connected to your laptop (Tailscale)" line stays in the notification shade; reminders ring
with **Snooze 10 min** and **Done** buttons.

## Talking to ARYA

* **🎙 Talk** in the app (top right), the **Talk to ARYA** Quick Settings tile (pull down the shade, edit tiles,
  drag it in), the home-screen **widget**, or long-press the ARYA icon → **Talk**.
* As your phone's assistant: Settings → Apps → Default apps → **Digital assistant app** → ARYA. Then
  long-pressing the power button (or your earbuds' assistant gesture) opens ARYA listening, after unlocking.
* Speak; it sends when you pause. ARYA's answer plays in its own voice as it's written (first words in about two
  seconds); then it listens for a follow-up. Tap the circle to interrupt ARYA, or to send before the pause.
* ARYA opens as a panel over the app you're in (like Google's assistant), not as a new screen. Tap above the
  panel, or ✕, to close it.
* **"What does this say?"** Opened with the assistant gesture (hold the power button, or long-press Home with
  3-button navigation), ARYA can answer about the app underneath: "what does this say?", "summarise this", "who
  sent this?", "translate it", "read this to me". Turn on **Use text from screen** in Settings → Apps → Default
  apps → Digital assistant app. A **Screen: WhatsApp ✕** chip shows which screen ARYA may read; tap it to keep
  that screen out of the conversation.
  * Only the screen's *text* is used, never a screenshot, and password fields are skipped. Apps that hide their
    screen from assistants (banking) share nothing.
  * The laptop is told only the app's name. It asks the phone for the text only when what you said is about the
    screen; for anything else the text never leaves the phone. It is forgotten after 5 minutes.
  * Without the laptop: "read this to me" reads it out on the phone, and the offline brain (if downloaded)
    answers the rest on the phone.
* Your voice goes over Tailscale to your laptop only: the laptop's Whisper hears it and Piper speaks the answer.
  Nothing goes to Google. The phone's limits still apply (no files, clipboard or commands).

## How it works

* `GET /api/wait?after=<id>` is a long poll: the laptop answers the moment something happens, or after 50 s;
  the reply holds everything after `<id>`, so a phone that was offline catches up (the last 200 events are kept
  in `%LOCALAPPDATA%\ARYA\phone_events.jsonl`).
* The pairing key from the QR code is sent as `Authorization: Bearer …`; "new phone link" on the laptop locks
  every paired phone out.
* The app tries the Tailscale address first and the home Wi-Fi address second, backing off 2 s → 60 s.
* The phone still can't touch files, the clipboard or commands on the laptop.

## Updates and signing

Each push to `android/` builds a new APK. To install updates over the old app, the APK must be signed with the
same key every time: create one (`keytool -genkeypair -keystore arya.jks -alias arya -keyalg RSA -keysize 3072
-validity 10000`) and add repository secrets `ARYA_KEYSTORE_B64` (the file, base64), `ARYA_KEYSTORE_PASSWORD`,
`ARYA_KEY_ALIAS`, `ARYA_KEY_PASSWORD`. Without them the APK is debug-signed and a new version needs an uninstall
first (and a new scan).
