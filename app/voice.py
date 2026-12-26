"""Speech in and out: faster-whisper for STT and Piper for TTS, both running locally."""

import io
import re
import wave

import av
from av.error import InvalidDataError
from faster_whisper import WhisperModel
from huggingface_hub import hf_hub_download
from piper_tts import PiperVoice

from app.agent import CITATION, Reply
from app.config import settings

PIPER_VOICE = "en/en_US/ljspeech/medium/en_US-ljspeech-medium.onnx"
VOCABULARY = "Acme HR and IT helpdesk. Employee IDs: E102, E104. VPN, laptop, annual leave, ticket."
# For the reply to "shall I create the ticket?", where a lone "yes" is otherwise often misheard.
YES_OR_NO = "Shall I create the ticket? Yes, please. No, thanks. Yes. No."


MAX_SECONDS = 60


class NoAudio(ValueError):
    pass


class TooLong(ValueError):
    pass


def check_length(audio: bytes) -> None:
    """Stops at the limit, because an hour of speech can fit in 1.4 MB and take minutes to transcribe.
    Counts the sound itself: what the file says about its length may be missing or wrong."""
    with av.open(io.BytesIO(audio), metadata_errors="ignore") as file:
        if not file.streams.audio:
            raise NoAudio  # an image, or a video without sound
        seconds, frames = 0.0, file.decode(audio=0)
        while True:
            try:
                frame = next(frames)
            except StopIteration:
                return
            except InvalidDataError:  # faster-whisper skips damaged parts as well
                continue
            seconds += frame.samples / frame.sample_rate
            if round(seconds, 3) > MAX_SECONDS:
                raise TooLong


def tidy_employee_ids(text: str) -> str:
    """Speech recognition writes "E102" in several ways, such as "E-102" or "e 1 0 2"."""
    return re.sub(
        r"\b[Ee][ .-]{0,2}(\d)[ ,.-]{0,2}(\d)[ ,.-]{0,2}(\d)\b(?![ -]?\d)", r"E\1\2\3", text
    )


def speakable(reply: Reply) -> str:
    """The guarded answer, minus the citation labels, with the policy names read out at the end."""
    text = CITATION.sub("", reply.answer)
    text = re.sub(r"\s+([.,;?!])", r"\1", text).replace("*", "").replace(" > ", ", ").strip()
    policies = dict.fromkeys(
        s.title.split(":")[0] for s in reply.sources if s.label != "Employee database"
    )
    return f"{text} Source: {' and '.join(policies)}." if policies else text


class Voice:
    def __init__(self) -> None:
        self.stt = WhisperModel(settings.whisper_model, device="cpu", compute_type="int8")
        self.load_tts()

    def load_tts(self) -> None:
        config = hf_hub_download("rhasspy/piper-voices", f"{PIPER_VOICE}.json")
        self.tts = PiperVoice.load(hf_hub_download("rhasspy/piper-voices", PIPER_VOICE), config)

    def transcribe(self, audio: bytes, yes_or_no: bool = False) -> str:
        check_length(audio)
        segments, _ = self.stt.transcribe(
            io.BytesIO(audio),
            language="en",
            initial_prompt=YES_OR_NO if yes_or_no else VOCABULARY,
            vad_filter=True,
        )
        return tidy_employee_ids(" ".join(s.text.strip() for s in segments))

    def speak(self, text: str) -> bytes:
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as wav:
            self.tts.synthesize_wav(text, wav)
        return buffer.getvalue()
