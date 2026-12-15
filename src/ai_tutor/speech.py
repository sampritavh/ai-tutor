"""Speech to text, on this Mac. Her voice never leaves the machine and the audio is never stored."""

import io
import logging
import threading

import av
import numpy as np

from .config import config

log = logging.getLogger(__name__)

SAMPLE_RATE = 16000
MAX_SECONDS = 60
MAX_BYTES = 4 * 1024 * 1024  # a minute of browser audio is well under this

_model = None
_lock = threading.Lock()  # one clip at a time; the CPU is shared with everything else


class AudioError(ValueError):
    pass


def decode(data: bytes) -> np.ndarray:
    """Browser audio (webm/opus from Chrome, mp4/aac from Safari) → 16 kHz mono float32."""
    try:
        with av.open(io.BytesIO(data), mode="r") as container:
            stream = next(s for s in container.streams if s.type == "audio")
            resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
            chunks: list[np.ndarray] = []
            total = 0
            for frame in container.decode(stream):
                for out in resampler.resample(frame):
                    arr = out.to_ndarray().reshape(-1)
                    chunks.append(arr)
                    total += arr.size
                if total > SAMPLE_RATE * MAX_SECONDS:
                    break
            for out in resampler.resample(None):
                chunks.append(out.to_ndarray().reshape(-1))
    except (av.error.FFmpegError, StopIteration, OSError) as e:
        raise AudioError("couldn't read that recording") from e
    if not chunks:
        raise AudioError("the recording was empty")
    audio = np.concatenate(chunks)[: SAMPLE_RATE * MAX_SECONDS]
    return audio.astype(np.float32) / 32768.0


def _get_model():
    global _model
    if _model is None:
        from faster_whisper import WhisperModel

        log.info("loading speech model %s", config.speech_model)
        _model = WhisperModel(config.speech_model, device="cpu", compute_type="int8", cpu_threads=4)
    return _model


def transcribe(data: bytes) -> str:
    if len(data) > MAX_BYTES:
        raise AudioError("that recording is too long")
    audio = decode(data)
    if audio.size < SAMPLE_RATE // 4:
        return ""
    with _lock:
        segments, _ = _get_model().transcribe(
            audio,
            language="en",
            beam_size=5,
            vad_filter=True,  # skips silence, and stops Whisper inventing words in it
            condition_on_previous_text=False,
        )
        text = " ".join(s.text.strip() for s in segments if s.no_speech_prob < 0.6)
    return text.strip()
