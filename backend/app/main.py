"""FastAPI application: piano audio -> sheet music.

Pipeline per request:
  upload (any audio format) -> audio.decode_and_wav (ffmpeg fallback)
    -> estimate tempo (librosa) unless supplied
    -> transcription.transcribe_wav (basic-pitch, polyphonic)
    -> notation.midi_to_musicxml (music21: grand staff, tempo, time signature)
    -> JSON {musicXml, midiBase64, stats}

A separate /api/renotate re-runs only the (fast) notation step from the returned
MIDI, so the UI can change tempo/time-signature without re-running inference.
"""

from __future__ import annotations

import base64
import binascii
import logging
import os
import re
import shutil
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.base import BaseHTTPMiddleware

from . import audio, notation, transcription
from .schemas import (
    TIME_SIG_PATTERN,
    HealthResponse,
    RenotateRequest,
    RenotateResponse,
    Stats,
    TranscribeResponse,
)

# Cap uploads to keep memory/CPU bounded (basic-pitch + music21 are not free).
MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MB
# Cap audio duration so a single long clip can't monopolize a threadpool worker.
MAX_AUDIO_SECONDS = 600  # 10 minutes
# Whitelist of allowed audio file extensions.
ALLOWED_AUDIO_EXTENSIONS = {
    ".wav", ".mp3", ".flac", ".ogg", ".oga", ".m4a", ".webm", ".aiff", ".aif", ".aac", ".wma",
}

logger = logging.getLogger("note_for_note")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Warm the model so the first real request isn't slow. Failure is tolerated;
    # /api/health will report model_loaded=false.
    transcription.warm_up()
    yield


app = FastAPI(title="Note-4-Note", version="0.4.0", lifespan=lifespan)

# Allow the Vite dev server (and a configurable extra origin) to call the API.
_origins = ["http://localhost:5173", "http://127.0.0.1:5173"]
_frontend_origin = os.environ.get("FRONTEND_ORIGIN", "").strip()
if _frontend_origin:
    # Validate the origin is a well-formed URL scheme before trusting it.
    from urllib.parse import urlparse

    parsed = urlparse(_frontend_origin)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        _origins.append(parsed.geturl())
    else:
        logger.warning(
            "FRONTEND_ORIGIN=%r ignored — must be a well-formed URL "
            "with http/https scheme and a netloc",
            _frontend_origin,
        )

app.add_middleware(
    CORSMiddleware,
    allow_origins=_origins,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type"],
)

# Request-ID middleware: generates a UUID per request and attaches it to
# the response header and the logging context for tracing.
class RequestIDMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        request_id = request.headers.get("X-Request-ID", str(uuid.uuid4()))
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        return response


app.add_middleware(RequestIDMiddleware)


def _validate_time_signature(time_signature: str) -> None:
    if not re.fullmatch(TIME_SIG_PATTERN, time_signature):
        raise HTTPException(
            status_code=400,
            detail=f'Invalid time signature "{time_signature}"; expected e.g. "4/4".',
        )


@app.get("/api/health", response_model=HealthResponse)
def health() -> HealthResponse:
    return HealthResponse(
        status="ok",
        model_loaded=transcription.is_model_loaded(),
        ffmpeg_available=shutil.which("ffmpeg") is not None,
        lilypond_available=shutil.which("lilypond") is not None,
    )


def _to_stats(stats: notation.TranscriptionStats) -> Stats:
    return Stats(
        note_count=stats.note_count,
        duration_seconds=stats.duration_seconds,
        tempo_bpm=stats.tempo_bpm,
        time_signature=stats.time_signature,
        key_signature=stats.key_signature,
    )


def _run_pipeline(
    data: bytes,
    filename: str | None,
    tempo: float | None,
    time_signature: str,
) -> TranscribeResponse:
    """Blocking transcription pipeline; run inside a threadpool."""
    wav_path, samples, sr = audio.decode_and_wav(data, filename)
    try:
        duration = audio.duration_seconds(samples, sr)
        if duration > MAX_AUDIO_SECONDS:
            raise audio.InputError(f"Audio too long ({duration:.0f}s; max {MAX_AUDIO_SECONDS}s).")
        if tempo is None:
            tempo = audio.estimate_tempo(samples, sr)
        midi = transcription.transcribe_wav(wav_path)
    finally:
        audio._safe_unlink(wav_path)

    music_xml = notation.midi_to_musicxml(midi, tempo=tempo, time_signature=time_signature)
    stats = notation.compute_stats(midi, tempo_bpm=tempo, time_signature=time_signature)
    midi_b64 = base64.b64encode(notation.midi_bytes(midi)).decode("ascii")

    return TranscribeResponse(musicXml=music_xml, midiBase64=midi_b64, stats=_to_stats(stats))


@app.post("/api/transcribe", response_model=TranscribeResponse)
async def transcribe(
    file: UploadFile = File(...),
    tempo: float | None = Form(default=None),
    time_signature: str = Form(default="4/4"),
) -> TranscribeResponse:
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="Empty upload.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"Audio too large (max {MAX_UPLOAD_BYTES // (1024 * 1024)} MB).",
        )
    # Validate file extension against an allowlist.
    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in ALLOWED_AUDIO_EXTENSIONS:
        allowed = ", ".join(sorted(ALLOWED_AUDIO_EXTENSIONS))
        raise HTTPException(
            status_code=415,
            detail=f"Unsupported format: {ext}. Allowed: {allowed}.",
        )
    if tempo is not None and tempo <= 0:
        raise HTTPException(status_code=400, detail="Tempo must be a positive BPM.")
    _validate_time_signature(time_signature)

    try:
        return await run_in_threadpool(_run_pipeline, data, file.filename, tempo, time_signature)
    except audio.InputError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except audio.AudioDecodeError as exc:
        raise HTTPException(status_code=415, detail=str(exc)) from exc
    except transcription.TranscriptionError as exc:
        logger.warning("Transcription error (filename=%r): %s", file.filename, exc)
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Unexpected error during transcription (filename=%r)", file.filename)
        raise HTTPException(
            status_code=500,
            detail="Transcription failed. Please try again or contact support.",
        ) from exc


def _run_renotate(req: RenotateRequest) -> RenotateResponse:
    """Fast notation-only re-render from previously transcribed MIDI."""
    midi_data = base64.b64decode(req.midiBase64)
    output_format = getattr(req, "outputFormat", "musicxml")
    music_xml, stats, out_midi, ly_text, ly_svg = notation.renotate_from_midi_bytes(
        midi_data,
        tempo=req.tempo,
        time_signature=req.timeSignature,
        split_point=req.splitPoint,
        output_format=output_format,
    )
    midi_b64 = base64.b64encode(out_midi).decode("ascii")
    return RenotateResponse(
        musicXml=music_xml,
        midiBase64=midi_b64,
        stats=_to_stats(stats),
        lilypondText=ly_text,
        lilypondSvg=ly_svg,
    )


@app.post("/api/renotate", response_model=RenotateResponse)
async def renotate(req: RenotateRequest) -> RenotateResponse:
    if not req.midiBase64:
        raise HTTPException(status_code=400, detail="Missing midiBase64.")
    try:
        return await run_in_threadpool(_run_renotate, req)
    except notation.NotationError as exc:
        logger.warning("Renotation error: %s", exc)
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except binascii.Error as exc:
        raise HTTPException(status_code=400, detail=f"Invalid base64 MIDI data: {exc}") from exc
    except Exception as exc:
        logger.exception("Unexpected error during renotation")
        raise HTTPException(status_code=400, detail="Renotation failed. Please try again.") from exc
