# Voice memos

Optional and off until an admin switches speech recognition on. The [README](../README.md) has the overview.

## Voice memos (optional)

Open the microphone button in the header, hold the record button, speak, release.
For anything longer than a sentence, swipe up while holding: the recording locks
and keeps running with your thumb off the button, and the next tap stops it. The
recording is transcribed, cleaned up by whichever chat model you have selected —
filler removed, bullet lists and tables where the content calls for them, nothing
added and nothing dropped — and shown to you for review. Save, and it becomes one
Markdown file per memo in `PaperlessBrain Memos/` inside your vault, named
`26-08-08 Topic.md`, searchable in chat like any other note.

The dialog also takes an **existing audio file** — wav, m4a, mp3, ogg, flac —
which is the way in for a recording made on your phone's own voice recorder or a
call you already captured. And with no microphone at all (or no HTTPS) you can
simply type the memo. All three routes end in the same review-then-file step.

It is **not** a chat feature. Pressing the button is what tells the app you mean
a memo, so nothing has to guess whether "remind me to…" was meant as a memory, a
deadline or a note to yourself.

**An admin picks where speech is recognised**, under *Admin > Voice*:

- **On this server**: PaperlessBrain downloads the model and runs it itself
  (faster-whisper, CPU). `large-v3-turbo` (1.6 GB) recognises best; `small` and
  `base` need less memory and time. The model leaves the memory ten minutes after
  the last recording.
- **Remote**: anything with an OpenAI-compatible `/v1/audio/transcriptions`. Enter
  the address with the `/v1`, and the API key if there is one. *Test* sends a second
  of silence.
- **Off**: the microphone button is hidden everywhere.

| Remote option | Notes |
|---|---|
| [hwdsl2/docker-whisper](https://github.com/hwdsl2/docker-whisper) | faster-whisper in one container, API key generated for you, CPU and CUDA images |
| [Speaches](https://github.com/speaches-ai/speaches) | loads models on demand, also does TTS; no auth by default |
| [whisper.cpp](https://github.com/ggml-org/whisper.cpp) | no container needed; run `whisper-server --inference-path /v1/audio/transcriptions --convert` |
| Groq / OpenAI | hosted; your dictation leaves the house |

Dictation is one voice: with hwdsl2/whisper-server, leave `WHISPER_DIARIZATION`
off and set `WHISPER_BEAM=1` (settings of that server) — about twice as fast, with
no noticeable loss on dictation.

An installation that had `WHISPER_URL` in its `.env` keeps working: the values move
to the admin area at the first start, and the lines can then be deleted.

Each user then has **Settings > Voice** (on by default). There you also choose the dictation language, and can turn off the AI
clean-up: the memo is then saved as spoken. When it's configured, the chat mic switches to the same service too —
noticeably better than the browser's built-in speech recognition, at the cost of
no live preview while you talk.

CPU is fine. On 8 cores with `large-v3-turbo`, 30 seconds of German speech
transcribes in about 6 seconds. Don't put it on a GPU host that sleeps
([Sleeping GPU host](operations.md#sleeping-gpu-host)) — waiting for it to boot defeats the
point of quick capture.

Two things to know:

- **Recording needs HTTPS.** Browsers only grant microphone access over HTTPS or
  on `localhost`. Over plain `http://192.168.x.x:8080` the record button is
  disabled and says so. You can still type a memo.
- **Silence produces text.** Whisper answers non-speech with a confident stock
  phrase rather than nothing, so an accidental press would otherwise file a
  convincing memo about nothing. Recordings that are too short, or that come
  back as one of the known filler phrases, are rejected before anything is
  written.
