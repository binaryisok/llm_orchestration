import base64
import io
import wave
from contextlib import aclosing
from datetime import UTC, datetime
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request, Response

from app import prompts
from app.chat import run_turn
from app.internal import VOICE_PATH, WAV_LIMIT
from app.pipeline import Frame, Voice, generate
from app.retention import voice_retention
from app.transport import ProviderError

router = APIRouter()


class VoiceReply(Frame):
    transcript: str
    text: str
    audio: str
    sample_rate_hz: int = 24000
    retention: dict[str, str]


def read_audio(body: bytes) -> str:
    try:
        with wave.open(io.BytesIO(body), "rb") as wav:
            frames = wav.getnframes()
            if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (
                1,
                2,
                16000,
            ) or not 1 <= frames <= 960000:
                raise HTTPException(400)
            pcm = wav.readframes(frames)
            if len(pcm) != frames * 2:
                raise HTTPException(400)
    except (wave.Error, EOFError, RuntimeError) as exc:
        raise HTTPException(400) from exc
    return base64.b64encode(pcm).decode()


@router.post(
    VOICE_PATH,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "audio/wav": {
                    "schema": {
                        "type": "string",
                        "format": "binary",
                        "maxLength": WAV_LIMIT,
                    }
                }
            },
        }
    },
)
async def voice(request: Request, response: Response) -> VoiceReply:
    if (
        request.headers.get("content-type", "").split(";")[0].strip().lower()
        != "audio/wav"
    ):
        raise HTTPException(415)
    key = uuid4().hex
    turn = Voice(
        type="voice", client_message_id=key, audio=read_audio(await request.body())
    )
    request.state.prompt_version = prompts.VOICE.version
    gateway = request.app.state.gateway.for_tier(
        request.state.tier, "tutor", "transcribe", "speak"
    )
    response.headers["Cache-Control"] = "no-store"

    async def collect() -> VoiceReply:
        transcript = ""
        text = []
        audio = bytearray()
        async with aclosing(
            generate(gateway, str(request.state.owner), key, turn)
        ) as stream:
            async for kind, data in stream:
                if kind == "transcript":
                    transcript = data
                elif kind == "delta":
                    text.append(data)
                else:
                    audio.extend(base64.b64decode(data))
                    if len(audio) > gateway.audio.models["speak"].max_output_tokens:
                        raise ProviderError("speech too long")
        if not audio:
            raise ProviderError("empty speech")
        return VoiceReply(
            transcript=transcript,
            text="".join(text),
            audio=base64.b64encode(audio).decode(),
            retention=voice_retention(datetime.now(UTC)),
        )

    return await run_turn(request, collect())
