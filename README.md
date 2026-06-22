# Note-4-Note 🎹 → 🎼

Play piano, get sheet music. Note-4-Note takes audio of a piano performance —
**uploaded as a file or recorded live in the browser** — and performs
**Automatic Music Transcription (AMT)**, converting the sound wave note-for-note
into rendered, downloadable sheet music — engraved on a **grand staff**
(treble + bass). You can adjust **tempo and time signature** to correct the
rhythm (re-rendered instantly, without re-running the model), **play the
transcription back** (sampled piano), and **A/B it against your original
recording** to QA the result by ear.

Piano is *polyphonic* (chords / many notes at once), so this uses
[Spotify's **basic-pitch**](https://github.com/spotify/basic-pitch) neural model
rather than simple pitch detection. The resulting MIDI is converted to a
declarative music21 Score (the shared intermediate representation), then
serialized to **MusicXML** with [music21](https://www.music21.org/) for
interactive rendering in the browser with
[OpenSheetMusicDisplay](https://opensheetmusicdisplay.org/), or to
**LilyPond** for publication-quality engraved output.

## Features

- 🎙️ **Two ways in** — upload an audio file *or* record live from the mic in the browser.
- 🎹 **Polyphonic transcription** — chords and overlapping notes via Spotify basic-pitch.
- 🎼 **Grand-staff notation** — output engraved on treble + bass staves (split at middle C).
- 🕐 **Tempo & time-signature controls** — tempo is auto-estimated (librosa) and editable;
  pick the time signature. Changes **re-render instantly via `/api/renotate`** without
  re-running the neural model.
- 🔊 **In-browser playback** — hear the transcription on a sampled piano (with a piano-roll),
  and a **cursor follows the engraved score** as it plays.
- 🅰️🅱️ **A/B against your recording** — play the original audio next to the transcription to QA by ear.
- 🖨️ **Export the chart** — download the engraved score as **PDF** (multi-page A4), **PNG**, or **SVG** (rendered client-side, matching what's on screen).
- ⬇️ **Downloads** — also export the raw **MusicXML**, **MIDI**, and **LilyPond** (`.ly`) source.
- 📰 **Publication-quality rendering** — toggle to "Publication" mode for LilyPond-engraved SVG output
  (requires `lilypond` on the server). The declarative `.ly` intermediate can be edited and
  re-rendered independently of the MIDI transcription step.
- 🔌 **Format-agnostic API** — `POST /api/transcribe` accepts any audio format (ffmpeg-backed),
  so `curl`/mobile/other clients work, not just this UI.

```
audio (file or mic)
   └─ browser: decode + downmix → mono WAV  (fast path)
       └─ POST /api/transcribe
           ├─ backend: decode any format (ffmpeg fallback) → 22.05 kHz mono WAV
           ├─ librosa → estimate tempo
           ├─ basic-pitch → polyphonic MIDI
           ├─ music21 → quantize → grand staff (treble + bass) → Score (declarative intermediate)
           │     ├─ → MusicXML  (interactive rendering)
           │     └─ → LilyPond .ly → lilypond binary → SVG  (publication quality)
           └─ → { musicXml, midiBase64, stats, lilypondText?, lilypondSvg? }
               └─ frontend: OpenSheetMusicDisplay (Interactive) or LilyPond SVG (Publication)
                  ├─ tweak tempo / time signature → POST /api/renotate (fast, no model)
                  ├─ toggle outputFormat=lilypond for publication-quality re-render
                  └─ html-midi-player plays the MIDI (sampled piano) + A/B vs original
```

## Architecture

| Layer    | Tech                                            |
|----------|-------------------------------------------------|
| Frontend | React + TypeScript + Vite, OpenSheetMusicDisplay, html-midi-player |
| Backend  | FastAPI (Python), basic-pitch, music21, librosa, LilyPond |
| Audio    | Web Audio API (client) + ffmpeg (server)         |

```
backend/   FastAPI app + transcription pipeline (see backend/README.md)
frontend/  React/Vite single-page app
```

### Hybrid audio decoding
The browser normalizes any input to a mono WAV before upload (the *fast path*,
sidestepping cross-browser codec quirks). The backend can **also** decode raw
compressed audio (mp3/m4a/webm/…) via **ffmpeg**, so the `POST /api/transcribe`
API is usable by any client — `curl`, mobile, other front-ends — not just this UI.

## Quick start

### Backend
Dependencies are managed with [uv](https://docs.astral.sh/uv/).
```bash
cd backend
sudo apt-get install -y ffmpeg            # decodes non-WAV uploads server-side
sudo apt-get install -y lilypond          # optional: enables publication-quality rendering
uv sync                                   # create .venv + install from uv.lock
uv run uvicorn app.main:app --reload      # serves http://localhost:8000
```
Check it: `curl localhost:8000/api/health` → `{"status":"ok","model_loaded":true,...}`

> A `Dockerfile` is provided (`backend/Dockerfile`) that bundles ffmpeg + LilyPond + deps for deployment.

### Frontend
```bash
cd frontend
npm install
cp .env.example .env          # optional: point VITE_API_URL at your backend
npm run dev                   # serves http://localhost:5173
```
Open http://localhost:5173, upload a piano clip **or** click *Record mic*. The
sheet music renders on a grand staff with **tempo / time-signature controls**
(instant re-notation), **Original vs Transcription** playback for A/B QA,
**Interactive / Publication** view toggle (LilyPond engraving),
**Export chart** buttons (PDF / PNG / SVG), and MusicXML/MIDI/LilyPond downloads.

### Run with Docker (full stack)
```bash
docker compose up --build      # app at http://localhost:8080
```
This builds the FastAPI backend (with ffmpeg + LilyPond + a `/api/health` healthcheck) and an
nginx-served frontend. nginx proxies `/api` to the backend (same-origin, no CORS),
and the frontend waits for the backend to become healthy. The backend API is also
exposed directly on `http://localhost:8000`.

## Testing & linting

Backend (pytest synthesizes known tones and runs the full
decode → transcribe → notation pipeline; it loads the model, so the first run is slow):
```bash
cd backend && uv run ruff check . && uv run pytest
```

Frontend (ESLint + Prettier + Vitest):
```bash
cd frontend && npm run lint && npm run format && npm run test
```

A GitHub Actions workflow (`.github/workflows/ci.yml`) runs all of the above —
backend (ruff + pytest) and frontend (lint + format + build + test) — on every PR.

## Scope (v1) & known limitations
- **Piano only** — single instrument, no source separation.
- Time signature defaults to **4/4** (adjustable in the UI); key is estimated by music21.
- Tempo is auto-estimated and editable, but the rhythmic grid is fixed to 16th notes
  (no triplets/tuplets yet).
- Recordings are transcribed **after you stop** (no real-time streaming yet).
- Accuracy is model-bounded: fast/dense passages, soft notes, and sustain-pedal
  blur can transcribe imperfectly. Detection thresholds are tunable in
  `backend/app/transcription.py` (`TranscriptionParams`).

## License
[Apache 2.0](./LICENSE) © CJ Barker
