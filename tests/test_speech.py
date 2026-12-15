"""Voice input. The speech model is stubbed; decoding uses a real (tiny) audio file."""

import shutil
import subprocess
import wave

import numpy as np
import pytest
from fastapi.testclient import TestClient
from test_app import LAN, setup, student  # noqa: F401

from ai_tutor import auth, db, speech
from ai_tutor.app import app


@pytest.fixture(autouse=True)
def fake_model(monkeypatch):
    heard = []

    def transcribe(data):
        heard.append(data)
        if data == b"not audio":
            raise speech.AudioError("couldn't read that recording")
        return "the sun rises in the east"

    monkeypatch.setattr(speech, "transcribe", transcribe)
    return heard


def test_she_gets_text_back():
    r = student("little").post("/speech", files={"audio": ("speech", b"fake-webm", "audio/webm")})
    assert r.status_code == 200 and r.json() == {"text": "the sun rises in the east"}


def test_needs_her_to_be_signed_in():
    r = TestClient(app, headers=LAN).post("/speech", files={"audio": ("s", b"x", "audio/webm")}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_study_hours_apply(fake_model):
    db.set_setting("allowed_hours", {d: None for d in auth.DAYS})
    r = student().post("/speech", files={"audio": ("s", b"x", "audio/webm")})
    assert r.status_code == 403 and not fake_model


def test_bad_audio_is_a_friendly_error():
    r = student().post("/speech", files={"audio": ("s", b"not audio", "audio/webm")})
    assert r.status_code == 400 and "Try again" in r.json()["error"]


def test_too_many_recordings():
    c = student()
    codes = [c.post("/speech", files={"audio": ("s", b"x", "audio/webm")}).status_code for _ in range(22)]
    assert codes[-1] == 429 and codes[0] == 200


def test_pages_have_voice_buttons_markup():
    page = student().post("/conversations", data={"book_id": 1}, follow_redirects=True).text
    assert "data-voice" in page


@pytest.mark.skipif(not shutil.which("afconvert"), reason="needs macOS afconvert")
def test_decode_real_aac(tmp_path):
    wav = tmp_path / "t.wav"
    sr = 16000
    tone = (np.sin(np.linspace(0, 2 * np.pi * 440, sr)) * 12000).astype("<i2")
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr); w.writeframes(tone.tobytes())
    m4a = tmp_path / "t.m4a"
    subprocess.run(["afconvert", "-f", "mp4f", "-d", "aac", str(wav), str(m4a)], check=True)
    audio = speech.decode(m4a.read_bytes())
    assert 0.9 < audio.size / sr < 1.2 and audio.dtype == np.float32 and np.abs(audio).max() > 0.1
    with pytest.raises(speech.AudioError):
        speech.decode(b"definitely not audio")
