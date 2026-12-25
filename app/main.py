"""HTTP API and web page."""

import base64
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated
from uuid import uuid4

from av.error import FFmpegError
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.agent import Helpdesk, Reply
from app.voice import Voice, speakable

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

MAX_AUDIO_BYTES = 10 * 1024 * 1024
INDEX_HTML = Path(__file__).parent / "static" / "index.html"
SessionId = Annotated[str, Field(min_length=1, max_length=64)]


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.helpdesk = await Helpdesk.create()
    app.state.voice = await run_in_threadpool(Voice)
    yield


app = FastAPI(title="HR/IT helpdesk agent", lifespan=lifespan)


class ChatRequest(BaseModel):
    message: str
    session_id: SessionId = Field(default_factory=lambda: uuid4().hex)


class ChatResponse(Reply):
    session_id: str


class VoiceResponse(ChatResponse):
    audio_wav_base64: str


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(INDEX_HTML)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/chat")
async def chat(request: ChatRequest) -> ChatResponse:
    reply = await app.state.helpdesk.ask(request.message, request.session_id)
    return ChatResponse(**reply.model_dump(), session_id=request.session_id)


@app.post("/api/voice")
async def voice(
    audio: Annotated[UploadFile, File()], session_id: Annotated[SessionId | None, Form()] = None
) -> VoiceResponse:
    data = await audio.read(MAX_AUDIO_BYTES + 1)
    if len(data) > MAX_AUDIO_BYTES:
        raise HTTPException(413, "The recording is too long.")
    session_id = session_id or uuid4().hex
    try:
        transcript = await run_in_threadpool(app.state.voice.transcribe, data)
    except FFmpegError:
        raise HTTPException(422, "The recording could not be read as audio.")
    if not transcript:
        raise HTTPException(422, "I didn't hear anything. Please try again.")

    # Same call as /api/chat, so speech passes through the same guardrails.
    reply = await app.state.helpdesk.ask(transcript, session_id)
    speech = await run_in_threadpool(app.state.voice.speak, speakable(reply))
    return VoiceResponse(
        **reply.model_dump(),
        session_id=session_id,
        audio_wav_base64=base64.b64encode(speech).decode(),
    )
