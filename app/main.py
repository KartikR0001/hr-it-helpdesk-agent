"""HTTP API and web page."""

import base64
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated
from uuid import uuid4

from av.error import FFmpegError
from fastapi import Cookie, Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app import auth
from app.agent import MAX_QUESTION_CHARS, Helpdesk, Reply, Step, milliseconds_since
from app.auth import User
from app.config import settings
from app.voice import MAX_SECONDS, NoAudio, TooLong, Voice, speakable

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

MAX_AUDIO_BYTES = 10 * 1024 * 1024
TOO_LONG = f"The recording is too long. Please keep it under {MAX_SECONDS} seconds."
INDEX_HTML = Path(__file__).parent / "static" / "index.html"
SESSION_COOKIE = "helpdesk_session"
SessionId = Annotated[str, Field(min_length=1, max_length=64)]


@asynccontextmanager
async def lifespan(app: FastAPI):
    auth.secret()  # refuse to start without a signing secret
    if settings.demo_login:
        logging.warning("DEMO_LOGIN is on: anyone can log in as any employee. Use company SSO for real data.")
    app.state.helpdesk = await Helpdesk.create()
    app.state.voice = await run_in_threadpool(Voice)
    yield


app = FastAPI(title="HR/IT helpdesk agent", lifespan=lifespan)
# A website can point its own name at 127.0.0.1, but the browser then sends that name as the host.
app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts, www_redirect=False)


@app.exception_handler(RequestValidationError)
async def invalid_request(request: Request, error: RequestValidationError) -> JSONResponse:
    """Without the details, because they repeat what the user sent."""
    detail = f"That request is not valid. A question can have up to {MAX_QUESTION_CHARS} characters."
    return JSONResponse({"detail": detail}, status_code=422)


SessionCookie = Annotated[str | None, Cookie(alias=SESSION_COOKIE)]


def current_user(token: SessionCookie = None) -> User:
    user = auth.read_session(token)
    if not user:
        raise HTTPException(401, "Please log in.")
    return user


CurrentUser = Annotated[User, Depends(current_user)]


class LoginRequest(BaseModel):
    employee_id: str


class ChatRequest(BaseModel):
    message: Annotated[str, Field(max_length=MAX_QUESTION_CHARS)]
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
    return {"status": "ok", "model": settings.llm_model}


@app.get("/api/session")
def session(token: SessionCookie = None) -> dict:
    """What the page needs to show either the chat or the demo login."""
    return {
        "user": auth.read_session(token),
        "demo_employees": auth.DEMO_EMPLOYEES if settings.demo_login else {},
    }


@app.post("/api/login")
def login(credentials: LoginRequest, request: Request, response: Response) -> User:
    user = auth.demo_login(credentials.employee_id)
    if not user:
        raise HTTPException(403, "Login failed.")
    response.set_cookie(
        SESSION_COOKIE,
        auth.session_token(user),
        max_age=auth.SESSION_SECONDS,
        httponly=True,  # page scripts cannot read it
        samesite="strict",  # other sites cannot use it
        secure=request.url.scheme == "https",
    )
    return user


@app.post("/api/logout")
def logout(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE)


@app.post("/api/chat")
async def chat(request: ChatRequest, user: CurrentUser) -> ChatResponse:
    reply = await app.state.helpdesk.ask(request.message, request.session_id, user)
    return ChatResponse(**reply.model_dump(), session_id=request.session_id)


@app.post("/api/voice")
async def voice(
    user: CurrentUser,
    audio: Annotated[UploadFile, File()],
    session_id: Annotated[SessionId | None, Form()] = None,
) -> VoiceResponse:
    data = await audio.read(MAX_AUDIO_BYTES + 1)
    if len(data) > MAX_AUDIO_BYTES:
        raise HTTPException(413, TOO_LONG)
    session_id = session_id or uuid4().hex
    yes_or_no = await app.state.helpdesk.is_waiting(session_id, user)
    start = time.perf_counter()
    try:
        transcript = await run_in_threadpool(app.state.voice.transcribe, data, yes_or_no)
    except TooLong:
        raise HTTPException(413, TOO_LONG)
    except (FFmpegError, NoAudio):
        raise HTTPException(422, "The recording could not be read as audio.")
    if not transcript:
        raise HTTPException(422, "I didn't hear anything. Please try again.")

    heard = Step(name="Speech to text", result="Transcribed", ms=milliseconds_since(start))

    # Same call as /api/chat, so speech passes through the same guardrails.
    reply = await app.state.helpdesk.ask(transcript, session_id, user)
    start = time.perf_counter()
    speech = await run_in_threadpool(app.state.voice.speak, speakable(reply))
    spoken = Step(name="Text to speech", result="Spoken", ms=milliseconds_since(start))
    reply.trace = [heard, *reply.trace, spoken]
    return VoiceResponse(
        **reply.model_dump(),
        session_id=session_id,
        audio_wav_base64=base64.b64encode(speech).decode(),
    )
