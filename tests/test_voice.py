"""What the voice endpoint does with recordings that it cannot or should not transcribe. The real
decoder reads real files; only the speech model is replaced."""

import io

import av
import numpy as np
import pytest
from fastapi.testclient import TestClient

from app import auth, main
from app.agent import Reply
from app.auth import User
from app.voice import Voice

RATE = 16000
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d49444154789c6360000002000001e221bc330000000049454e44ae426082"
)


def recording(seconds, codec="pcm_s16le", container="wav"):
    buffer = io.BytesIO()
    with av.open(buffer, "w", format=container) as file:
        stream = file.add_stream(codec, rate=RATE, layout="mono")
        for start in range(0, int(seconds * RATE), RATE):
            samples = min(RATE, int(seconds * RATE) - start)
            frame = av.AudioFrame.from_ndarray(np.zeros((1, samples), np.int16), format="s16", layout="mono")
            frame.rate, frame.pts = RATE, start
            file.mux(stream.encode(frame))
        file.mux(stream.encode())
    return buffer.getvalue()


def video_without_sound():
    buffer = io.BytesIO()
    with av.open(buffer, "w", format="mp4") as file:
        stream = file.add_stream("mpeg4", rate=5)
        stream.width = stream.height = 64
        stream.pix_fmt = "yuv420p"
        for _ in range(5):
            file.mux(stream.encode(av.VideoFrame.from_ndarray(np.zeros((64, 64, 3), np.uint8))))
        file.mux(stream.encode())
    return buffer.getvalue()


class SpeechModel:
    """Decodes like faster-whisper, and then hears the text it was given."""

    def __init__(self):
        self.text, self.calls = "How many days carry over?", 0

    def transcribe(self, audio, **options):
        from faster_whisper.audio import decode_audio

        decode_audio(audio)
        self.calls += 1
        return [type("Segment", (), {"text": self.text})] if self.text else [], None


class Agent:
    def __init__(self):
        self.asked = []

    async def is_waiting(self, session_id, user):
        return False

    async def ask(self, question, session_id, user):
        self.asked.append(question)
        return Reply(question=question, answer="Up to 5 days.", outcome="answered")


@pytest.fixture
def app():
    voice = Voice.__new__(Voice)
    voice.stt = SpeechModel()
    voice.speak = lambda text: b"RIFF"
    main.app.state.voice, main.app.state.helpdesk = voice, Agent()
    client = TestClient(main.app, raise_server_exceptions=False)
    client.cookies.set(main.SESSION_COOKIE, auth.session_token(User("E102", "Priya Nair")))
    client.speak = lambda data: client.post("/api/voice", files={"audio": ("question", data)})
    return client


def assert_stopped(status, response):
    assert response.status_code == status
    assert main.app.state.helpdesk.asked == []


@pytest.mark.parametrize("seconds", [1, 60])
def test_a_recording_of_up_to_a_minute_is_answered(app, seconds):
    response = app.speak(recording(seconds))
    assert (response.status_code, response.json()["answer"]) == (200, "Up to 5 days.")


@pytest.mark.parametrize("file", [PNG, video_without_sound()], ids=["image", "video without sound"])
def test_a_file_without_sound_is_refused(app, file):
    assert_stopped(422, app.speak(file))


@pytest.mark.parametrize("file", [b"", b"not audio at all", recording(1)[:30]], ids=["empty", "text", "cut off"])
def test_a_broken_recording_is_refused(app, file):
    assert_stopped(422, app.speak(file))


def test_silence_is_not_a_question(app):
    main.app.state.voice.stt.text = ""
    response = app.speak(recording(1))
    assert_stopped(422, response)
    assert "didn't hear" in response.json()["detail"]


def test_a_file_over_the_size_limit_is_not_even_decoded(app, monkeypatch):
    monkeypatch.setattr(main, "MAX_AUDIO_BYTES", 1000)
    assert_stopped(413, app.speak(recording(1)))
    assert main.app.state.voice.stt.calls == 0
