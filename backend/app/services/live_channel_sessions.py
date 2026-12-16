"""Live call transcription, one stream per side: Deepgram Nova-3, or Speechmatics per language.
(LIVE_STT_PROVIDER can instead pick MAI streaming, or `mai_chunks`: MAI-2 through OpenRouter, a request per chunk of speech.)

The client streams both sides as AddChannelAudio (`rep` = mic, `prospect` = the call).
Deepgram Nova-3 `multi` transcribes Spanish and English, mixed, and settles text fastest; a
profile with a language it can't transcribe well (Catalan) goes to Speechmatics instead.
There, each side starts in the profile's main language. When the profile lists languages that
start can't transcribe (e.g. Catalan for a Spanish rep), a few seconds of that side's
speech go through Deepgram language ID; if it is confidently another language, that side
restarts in it and its buffered audio is replayed, so nothing said is lost. The client is
told with ChannelReset to drop that side's text from `from` on, which the new stream sends again.

Speechmatics realtime has no language ID and Deepgram streaming has none either; Deepgram's
file LID needs ~4 s of speech and answers in ~0.2 s.
"""

from __future__ import annotations

import asyncio
import base64
from array import array
from collections import deque
import json
import logging
import os
import re
import unicodedata
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional
from urllib.parse import urlencode

import websockets

from app.config import settings
from app.services import live_activity
from app.services.live_chunker import Chunk, ChunkCutter
from app.services.glossary import GlossaryService
from app.services.live_report import LiveReport
from app.services.live_voices import MAX_SPEECH_S, VoiceBook, VoiceEmbedder
from app.services.transcript_turns import without_foreign_script
from app.services.openrouter_stt import OpenRouterTranscriber, TranscriptionError
from app.services.session_entities import EntityTerm, normalize_stt_languages
from app.services.transcript_sanitize import sanitize_transcript
from app.services.stream_clock import StreamClock
from app.services.stt_channels import speechmatics_words
from app.services.usage import record_stt_usage

logger = logging.getLogger(__name__)

SPEECHMATICS_RT_URL = "wss://eu2.rt.speechmatics.com/v2"
DEEPGRAM_LIVE_URL = "wss://api.deepgram.com/v1/listen"
# MAI-Transcribe-2-Streaming through Vercel AI Gateway (no Azure quota needed). Its protocol:
# one start frame, raw PCM in binary frames, an audio-done frame; transcript parts come back.
MAI_GATEWAY_URL = "wss://ai-gateway.vercel.sh/v4/ai/transcription-model?ai-model-id=microsoft/mai-transcribe-2-streaming"
MAI_RATE = 24000
# The gateway closes a session after 25 minutes: a side moves to a fresh one before that.
MAI_SESSION_S = 24 * 60.0
# MAI is billed per second of audio sent: a side only sends while someone on it is speaking.
# Loud enough to send (RMS, about -50 dBFS: room noise stays under it, a soft voice doesn't).
SPEECH_RMS = 100
# A room is not silent, and MAI turns faint noise into words ("Right.", "Hello. Mm." on a quiet mic): the level that counts
# as speech follows the side's own noise floor (the quiet end of the last ~20 s of its audio) when that is high,
# never below SPEECH_RMS and never above SPEECH_RMS_MAX (speech on a mic is 1000+; what is under the cap still goes
# out when it is near speech: see HANG_S).
SPEECH_RMS_MAX = 250
NOISE_WINDOW_CHUNKS = 200
NOISE_FACTOR = 2.5
NOISE_MIN_CHUNKS = 50
# Kept before speech starts, so its first syllable isn't cut, and sent on after it stops.
PRE_ROLL_S = 0.3
HANG_S = 0.6
# MAI settles a sentence's last words only while audio keeps coming: after speech, the side's own
# quiet goes on out until nothing is left unsettled, for at most this long. On real calls it
# settled 1.1-2.3 s after speech stopped (once 3.4 s); with only the 0.6 s above it never did
# until someone spoke again.
SETTLE_TAIL_S = 3.4
# A side that stays quiet still sends a moment of silence, or the gateway closes after 5 minutes.
KEEPALIVE_S = 60.0
# Nova-3 `multi` code-switches between these; a profile with any other goes to Speechmatics.
DEEPGRAM_MULTI = {"en", "es", "fr", "de", "hi", "ru", "pt", "ja", "it", "nl"}
MAX_KEYTERMS = 50
BYTES_PER_SECOND = 16000 * 2
# Seconds of a side's speech at which its language is checked while it is still unknown.
OPENING_CHECKS_S = (4.0, 10.0, 20.0)
# Once known, checked again after this much more speech: calls do change language.
RECHECK_EVERY_S = 45.0
# Speech sent to language ID per check.
WINDOW_S = 8.0
# Deepgram's confidence needed before a side restarts in another language.
SWITCH_CONFIDENCE = 0.85
# Audio kept per side so a restart can replay what was said.
BUFFER_S = 90.0
# Speechmatics takes replayed audio faster than real time (34 s back in ~4 s).
REPLAY_CHUNK_BYTES = 3200
FINISH_TIMEOUT_S = 8.0
# At hang-up the last words are flushed and the client is told; providers answer in well under a second.
# The desktop stops waiting a second after this (DRAIN_MS), so a stream that never answers costs the cap, not 8 s.
FINISH_WAIT_S = 3.0
# A side whose stream fails mid-call (MAI's gateway closes with 1011 now and then) is reopened and its last audio replayed.
MAX_RECOVERIES = 5
RECOVER_BACKOFF_S = (0.3, 1.0, 2.0, 4.0, 8.0)
# Replay starts this long before the side's last settled words: their end is only approximate, and the client drops
# and re-takes the side's text from the replay's start, so an overlap costs nothing and loses nothing.
RECOVER_OVERLAP_S = 3.0
# MAI through OpenRouter: this many chunks in a row that no request could transcribe, and the side's stream is reopened.
MAX_CHUNK_FAILURES = 3
# Turn reads (LIVE_STT_TURN_READS_ENABLED): a chunk of a side that is still in its turn is sent with the turn's audio so
# far instead of alone, and its text replaces the turn's. MAI writes what it hears, and from a 1-3 s chunk of phone audio
# it guesses: replayed on 11 real calls (2026-11-19, same MAI), the prospect's text differed from the same audio read in
# 30 s windows by 17.8% chunk by chunk and by 8.8% with turn reads (invented words 7.3% -> 2.8%; the rep's 6.8% -> 3.4%),
# for the same number of requests, about 3x the audio sent and a request about 0.3 s slower.
# A turn: the side's chunks less than TURN_GAP_S apart, TURN_MAX_S at most, and nobody on the other side speaking since it
# began (their words would show between its own, and its text, replaced, would move after them).
TURN_GAP_S = 3.0
TURN_MAX_S = 20.0

_voice_embedder: Optional[VoiceEmbedder] = None


def voice_embedder() -> VoiceEmbedder:
    """The speaker model, shared by every call of this process."""
    global _voice_embedder
    if _voice_embedder is None:
        _voice_embedder = VoiceEmbedder(settings.LIVE_VOICES_MODEL_PATH)
    return _voice_embedder


def session_language(code: str, profile: list[str]) -> tuple[str, Optional[str]]:
    """Speechmatics language and domain for a detected language."""
    if code == "es" or (code == "en" and "es" in profile):
        # Spanish reps take calls in English too: the bilingual pack transcribes both.
        return "es", "bilingual-en"
    return code, None


def covered_languages(language: str, domain: Optional[str]) -> set[str]:
    return {"es", "en"} if domain == "bilingual-en" else {language}


def detection_languages(profile: list[str]) -> list[str]:
    langs = normalize_stt_languages(profile)
    if "es" in langs and "en" not in langs:
        langs.append("en")
    return langs


def needs_detection(profile: list[str], language: str, domain: Optional[str]) -> bool:
    """Only when the profile has a language the starting stream can't transcribe."""
    return bool(set(detection_languages(profile)) - covered_languages(language, domain))


@dataclass
class SideLanguage:
    """One side's language and when to check it, from the finals it has produced."""

    language: str
    domain: Optional[str]
    spans: list[tuple[float, float]] = field(default_factory=list)
    next_check: float = OPENING_CHECKS_S[0]
    opening: bool = True
    attempts: int = 0
    checking: bool = False

    def speech(self) -> float:
        return sum(end - start for start, end in self.spans)

    def add_final(self, start: float, end: float) -> None:
        if end > start:
            self.spans.append((start, end))

    def due(self) -> bool:
        return not self.checking and self.speech() >= self.next_check

    def window(self) -> Optional[tuple[float, float]]:
        """The latest speech, up to WINDOW_S of it, as one span of the side's audio."""
        if not self.spans:
            return None
        total = 0.0
        first = self.spans[-1][0]
        for start, end in reversed(self.spans):
            first = start
            total += end - start
            if total >= WINDOW_S:
                break
        return first, self.spans[-1][1]

    def switch_to(self, code: Optional[str], confidence: float) -> Optional[str]:
        """The language to restart in, or None to keep going."""
        if not code or confidence < SWITCH_CONFIDENCE:
            return None
        return None if code in covered_languages(self.language, self.domain) else code

    def checked(self, confident: bool) -> None:
        self.checking = False
        if self.opening:
            self.attempts += 1
            if confident or self.attempts >= len(OPENING_CHECKS_S):
                self.opening = False
            else:
                self.next_check = OPENING_CHECKS_S[self.attempts]
                return
        self.next_check = self.speech() + RECHECK_EVERY_S

    def restarted(self, language: str, domain: Optional[str], from_s: float) -> None:
        """The new stream sends this side's text from `from_s` again: count it once."""
        self.language, self.domain = language, domain
        self.spans = [span for span in self.spans if span[0] < from_s]


class PcmBuffer:
    """The last BUFFER_S of one side's audio, addressed in seconds since that side began."""

    def __init__(self, keep_s: float = BUFFER_S) -> None:
        self.keep = int(keep_s * BYTES_PER_SECOND)
        self.data = bytearray()
        self.dropped = 0

    def append(self, pcm: bytes) -> None:
        self.data.extend(pcm)
        excess = len(self.data) - self.keep
        if excess > 0:
            excess -= excess % 2
            del self.data[:excess]
            self.dropped += excess

    @property
    def start_s(self) -> float:
        return self.dropped / BYTES_PER_SECOND

    def slice(self, from_s: float, to_s: Optional[float] = None) -> tuple[bytes, float]:
        """Audio from `from_s` (or the oldest kept) to `to_s` (or now), and where it starts."""
        start = max(int(from_s * BYTES_PER_SECOND), self.dropped)
        start -= start % 2
        end = len(self.data) + self.dropped if to_s is None else int(to_s * BYTES_PER_SECOND)
        end = min(end, len(self.data) + self.dropped)
        return bytes(self.data[start - self.dropped : max(start, end) - self.dropped]), start / BYTES_PER_SECOND


def sound_key(word: str) -> str:
    """How a word sounds in Spanish, spelled one way: C/K/QU, B/V, Z/S and soft C, LL/Y,
    a final Y as I, a silent H, doubled letters once. Koby, Cobi, Covi and Cobee all read "kobi"."""
    w = unicodedata.normalize("NFD", word.lower())
    w = "".join(c for c in w if unicodedata.category(c) != "Mn")
    w = re.sub(r"[^a-zñ]", "", w)
    w = re.sub(r"c(?=[ei])", "s", w)
    w = re.sub(r"qu(?=[ei])", "k", w)
    w = w.replace("ch", "#").replace("ll", "y")
    w = w.translate(str.maketrans({"c": "k", "q": "k", "z": "s", "v": "b", "w": "b", "h": ""}))
    w = w.replace("#", "ch")
    w = re.sub(r"y$", "i", w)
    w = re.sub(r"ee$", "i", w)
    return re.sub(r"(.)\1+", r"\1", w)


# Everyday words a term must not sound like, or every "bale" would become a company called Vale.
_COMMON_SOUNDS = {
    sound_key(w)
    for w in (
        "vale bueno claro pues cosa como pero para esto esta este todo nada bien sabes hola gracias "
        "entonces porque donde cuando ahora mismo solo tambien tiene tienen hace hacer puede poder "
        "quiero quieres creo tengo vamos venga perfecto genial exacto verdad mira oye dime digo dice "
        "cada mucho poco mejor peor tipo caso semana mes dias tiempo empresa cliente clientes equipo "
        "llamada correo precio coste venta ventas datos parte otra otro otros otras gente "
        "molt també però perquè doncs aquí això això sí bé gràcies setmana "
        "that this have with what about okay yeah sure right well just like know think good great"
    ).split()
}
_WORD = re.compile(r"[^\W\d_]{4,}")


def glossary_terms(vocab: list[dict[str, Any]]) -> list[EntityTerm]:
    """The glossary's words and what they sound like, for fixing a bubble's text as it arrives."""
    return [
        EntityTerm(canonical=v["content"], aliases=tuple(v.get("sounds_like") or ()), kind="glossary")
        for v in vocab
        if v.get("content")
    ]


def glossary_sounds(terms: list[EntityTerm]) -> dict[str, str]:
    """Sound of each one-word term and listed sound-alike, to the term. Left out: words under four
    letters, ones that sound like an everyday word, and sounds two terms share."""
    sounds: dict[str, str] = {}
    clashes: set[str] = set()
    for term in terms:
        if " " in term.canonical.strip():
            continue
        for spelling in (term.canonical, *term.aliases):
            key = sound_key(spelling)
            if len(key) < 4 or key in _COMMON_SOUNDS or " " in spelling.strip():
                continue
            if sounds.get(key, term.canonical) != term.canonical:
                clashes.add(key)
            sounds[key] = term.canonical
    return {k: v for k, v in sounds.items() if k not in clashes}


def apply_glossary(text: str, terms: list[EntityTerm], sounds: Optional[dict[str, str]] = None) -> str:
    """The glossary's spelling for its words: listed sound-alikes exactly ("Vosify" for Vocify),
    then any word that sounds exactly like a term or a sound-alike ("Koby" for Cobee, listed as
    "Cobi"). A word that only resembles one is never changed."""
    if not terms or not text:
        return text
    text = sanitize_transcript(text, terms).text
    if not sounds:
        return text
    return _WORD.sub(lambda m: sounds.get(sound_key(m.group(0)), m.group(0)), text)


def live_provider(profile: list[str]) -> str:
    """Deepgram Nova-3 transcribes Spanish and English, mixed, and settles text fastest. A
    profile with a language it can't transcribe well (Catalan) stays on Speechmatics, which
    also checks each side's language and switches mid-call."""
    if not settings.DEEPGRAM_API_KEY:
        return "speechmatics"
    return "deepgram" if all(code in DEEPGRAM_MULTI for code in detection_languages(profile)) else "speechmatics"


class LiveStream:
    """One side's realtime session with one provider. Audio fed before it is ready waits in
    order. Results go to `on_event` as {"kind": partial|final|utterance_end|error|warning,
    "transcript", "start", "end", "words"}, in seconds since the side began."""

    provider = ""

    def __init__(
        self,
        label: str,
        language: str,
        domain: Optional[str],
        *,
        vocab: list[dict[str, Any]],
        offset_s: float,
        on_event: Callable[["LiveStream", dict[str, Any]], Awaitable[None]],
    ) -> None:
        self.label = label
        self.language = language
        self.domain = domain
        self.vocab = vocab
        self.offset_s = offset_s
        self.on_event = on_event
        self.queue: asyncio.Queue = asyncio.Queue()
        self.ready = asyncio.Event()
        self.finished = asyncio.Event()
        self.started_at: Optional[float] = None
        self.ended_at: Optional[float] = None
        self.task: Optional[asyncio.Task] = None
        # A restarted side's stream first catches up on replayed audio: not timed until it is live.
        self.live_from_s = 0.0
        # Seconds of audio fed so far, for providers whose results carry no times.
        self.fed_s = 0.0

    def feed(self, pcm: bytes) -> None:
        self.fed_s += len(pcm) / BYTES_PER_SECOND
        self.queue.put_nowait(pcm)

    def force_end(self) -> None:
        self.queue.put_nowait("force")

    def end(self) -> None:
        self.queue.put_nowait(None)

    def start(self, api_key: str) -> None:
        self.task = asyncio.create_task(self._run(api_key))

    def billed_seconds(self) -> float:
        if not self.started_at:
            return 0.0
        return (self.ended_at or time.monotonic()) - self.started_at

    async def _run(self, api_key: str) -> None:
        try:
            async with websockets.connect(
                self.url(), additional_headers=self.headers(api_key), subprotocols=self.subprotocols(api_key)
            ) as ws:
                await self.opened(ws)
                await asyncio.gather(self._send(ws), self._receive(ws))
        except Exception as e:
            logger.error("%s %s stream (%s) failed: %s", self.provider, self.label, self.language, e)
            await self.on_event(self, {"kind": "error", "reason": str(e)})
        finally:
            if self.ended_at is None:
                self.ended_at = time.monotonic()
            self.ready.set()
            self.finished.set()

    async def _send(self, ws: Any) -> None:
        await self.ready.wait()
        seq = 0
        while True:
            item = await self.queue.get()
            if item is None:
                await ws.send(json.dumps(self.end_message(seq)))
                return
            if item == "force":
                message = self.force_message()
                if message:
                    await ws.send(json.dumps(message))
                continue
            seq += 1
            await ws.send(self.frame(item))

    async def _receive(self, ws: Any) -> None:
        async for raw in ws:
            if isinstance(raw, bytes):
                continue
            for event in self.events(json.loads(raw)):
                await self.on_event(self, event)
                if event["kind"] in ("done", "error"):
                    # The provider has flushed everything. The close handshake that follows can take
                    # seconds (the MAI gateway answers it slowly), and hang-up must not wait for it.
                    if self.ended_at is None:
                        self.ended_at = time.monotonic()
                    self.finished.set()
                    return

    def subprotocols(self, api_key: str) -> Optional[list[str]]:
        return None

    def frame(self, pcm: bytes) -> bytes:
        return pcm

    # Per provider
    def url(self) -> str: raise NotImplementedError
    def headers(self, api_key: str) -> dict[str, str]: raise NotImplementedError
    async def opened(self, ws: Any) -> None: raise NotImplementedError
    def end_message(self, seq: int) -> dict[str, Any]: raise NotImplementedError
    def force_message(self) -> Optional[dict[str, Any]]: raise NotImplementedError
    def events(self, data: dict[str, Any]) -> list[dict[str, Any]]: raise NotImplementedError


class SpeechmaticsStream(LiveStream):
    provider = "speechmatics"

    def config(self) -> dict[str, Any]:
        cfg: dict[str, Any] = {
            "language": self.language,
            "operating_point": "enhanced",
            "enable_partials": True,
            "max_delay": 1.5,
            "max_delay_mode": "flexible",
            "conversation_config": {"end_of_utterance_silence_trigger": 0.6},
            "diarization": "none",
        }
        if self.domain:
            cfg["domain"] = self.domain
        if self.vocab:
            cfg["additional_vocab"] = self.vocab
        return cfg

    def url(self) -> str:
        return f"{SPEECHMATICS_RT_URL}/{self.language}"

    def headers(self, api_key: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {api_key}"}

    async def opened(self, ws: Any) -> None:
        await ws.send(
            json.dumps(
                {
                    "message": "StartRecognition",
                    "audio_format": {"type": "raw", "encoding": "pcm_s16le", "sample_rate": 16000},
                    "transcription_config": self.config(),
                }
            )
        )

    def end_message(self, seq: int) -> dict[str, Any]:
        return {"message": "EndOfStream", "last_seq_no": seq}

    def force_message(self) -> dict[str, Any]:
        return {"message": "ForceEndOfUtterance"}

    def events(self, data: dict[str, Any]) -> list[dict[str, Any]]:
        kind = data.get("message")
        meta = data.get("metadata") or {}
        start, end = meta.get("start_time"), meta.get("end_time")
        at = (start + self.offset_s) if isinstance(start, (int, float)) else None
        until = (end + self.offset_s) if isinstance(end, (int, float)) else at
        if kind == "RecognitionStarted":
            self.started_at = time.monotonic()
            self.ready.set()
            return []
        if kind in ("AddPartialTranscript", "AddTranscript"):
            return [
                {
                    "kind": "final" if kind == "AddTranscript" else "partial",
                    "transcript": meta.get("transcript", ""),
                    "words": speechmatics_words(data, self.offset_s),
                    "start": at,
                    "end": until,
                }
            ]
        if kind == "EndOfUtterance":
            return [{"kind": "utterance_end", "forced": bool(meta.get("forced") or data.get("forced")), "start": at, "end": until}]
        if kind == "Error":
            return [{"kind": "error", "reason": data.get("reason", "Unknown error")}]
        if kind == "Warning":
            return [{"kind": "warning", "reason": data.get("reason")}]
        if kind == "EndOfTranscript":
            return [{"kind": "done"}]
        return []


class DeepgramStream(LiveStream):
    """Nova-3 `multi`: Spanish and English (and the other languages it code-switches), mixed."""

    provider = "deepgram"

    def url(self) -> str:
        params: list[tuple[str, str]] = [
            ("model", "nova-3"),
            ("language", "multi" if self.language in DEEPGRAM_MULTI else self.language),
            ("encoding", "linear16"),
            ("sample_rate", "16000"),
            ("channels", "1"),
            ("interim_results", "true"),
            ("smart_format", "true"),
            ("punctuate", "true"),
            ("endpointing", "300"),
        ]
        params += [("keyterm", v["content"]) for v in self.vocab[:MAX_KEYTERMS] if v.get("content")]
        return f"{DEEPGRAM_LIVE_URL}?{urlencode(params)}"

    def headers(self, api_key: str) -> dict[str, str]:
        return {"Authorization": f"Token {api_key}"}

    async def opened(self, ws: Any) -> None:
        self.started_at = time.monotonic()
        self.ready.set()

    def end_message(self, seq: int) -> dict[str, Any]:
        return {"type": "CloseStream"}

    def force_message(self) -> dict[str, Any]:
        return {"type": "Finalize"}

    def events(self, data: dict[str, Any]) -> list[dict[str, Any]]:
        kind = data.get("type")
        if kind == "Results":
            alternative = ((data.get("channel") or {}).get("alternatives") or [{}])[0]
            start = float(data.get("start") or 0.0) + self.offset_s
            final = bool(data.get("is_final"))
            words = [
                {
                    "text": str(w.get("punctuated_word") or w.get("word") or ""),
                    "speaker": None,
                    "is_punct": False,
                    "start_ms": int((float(w.get("start") or 0.0) + self.offset_s) * 1000),
                    "end_ms": int((float(w.get("end") or 0.0) + self.offset_s) * 1000),
                }
                for w in alternative.get("words") or []
            ]
            out = [
                {
                    "kind": "final" if final else "partial",
                    "transcript": alternative.get("transcript") or "",
                    "words": words,
                    "start": start,
                    "end": start + float(data.get("duration") or 0.0),
                }
            ]
            if final and data.get("speech_final") and alternative.get("transcript"):
                out.append({"kind": "utterance_end", "forced": False, "start": out[0]["start"], "end": out[0]["end"]})
            return out
        if kind == "Error":
            return [{"kind": "error", "reason": data.get("description") or data.get("message") or "Deepgram error"}]
        return []


class Upsampler:
    """16 kHz to 24 kHz PCM16 by linear interpolation (3 samples out per 2 in). The last sample
    of each chunk starts the next, so chunk edges join without a gap."""

    def __init__(self) -> None:
        self.last: Optional[int] = None

    def __call__(self, pcm: bytes) -> bytes:
        samples = array("h")
        samples.frombytes(pcm[: len(pcm) - len(pcm) % 2])
        if not samples:
            return b""
        if self.last is not None:
            samples.insert(0, self.last)
        out = array("h")
        k = 0
        while 2 * k < 3 * (len(samples) - 1):
            j, frac = divmod(2 * k, 3)
            a = samples[j]
            out.append(a + (samples[j + 1] - a) * frac // 3)
            k += 1
        self.last = samples[-1]
        return out.tobytes()


def speech_level(pcm: bytes) -> float:
    """RMS of a PCM16 chunk."""
    samples = array("h")
    samples.frombytes(pcm[: len(pcm) - len(pcm) % 2])
    if not samples:
        return 0.0
    return (sum(x * x for x in samples) / len(samples)) ** 0.5


STREAM_ONCE_S = 8.0  # a piece sent to the streaming route in one go is given up after this long
STREAM_ONCE_FRAME = 3200


async def mai_stream_once(pcm: bytes, api_key: str) -> str:
    """One piece of speech through MAI-2-Transcribe-Streaming (Vercel AI Gateway) in one go: the backup of a chunk the
    batch route refuses. The connection takes about 0.15 s and the text is back about 1.5 s after the audio is sent (1.4 s
    for a 2 s piece, 1.9 s for a 6 s one; eight pieces of a real call, 2026-11-11). Raises when the route fails."""
    async with asyncio.timeout(STREAM_ONCE_S):
        ws = await websockets.connect(
            MAI_GATEWAY_URL, additional_headers={"Authorization": f"Bearer {api_key}"},
            subprotocols=["ai-gateway-transcription.v1", f"ai-gateway-auth.{api_key}"],
        )
        try:
            await ws.send(json.dumps({"type": "transcription-stream.start", "inputAudioFormat": {"type": "audio/pcm", "rate": MAI_RATE}}))
            upsample = Upsampler()
            for at in range(0, len(pcm), STREAM_ONCE_FRAME):
                await ws.send(upsample(pcm[at:at + STREAM_ONCE_FRAME]))
            await ws.send(json.dumps({"type": "transcription-stream.audio-done"}))
            text = ""
            async for raw in ws:
                if isinstance(raw, bytes):
                    continue
                data = json.loads(raw)
                kind = data.get("type")
                if kind == "transcript-delta":
                    text += data.get("delta") or ""
                elif kind == "finish":
                    return " ".join(text.split())
                elif kind == "error":
                    error = data.get("error")
                    raise RuntimeError(error.get("message") if isinstance(error, dict) else str(error or "MAI error"))
            raise RuntimeError("the stream closed before it finished")
        finally:
            # The gateway answers the close handshake slowly: not waited for.
            closing = asyncio.create_task(ws.close())
            _CLOSING.add(closing)
            closing.add_done_callback(_CLOSING.discard)


_CLOSING: set[asyncio.Task] = set()


class MaiStream(LiveStream):
    """MAI-Transcribe-2-Streaming via Vercel AI Gateway: 60 languages detected as they are spoken,
    Catalan included, so no language checks or restarts are needed."""

    provider = "mai"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.upsample = Upsampler()
        self.last_end = self.offset_s
        # All audio this side heard (times come from it) and what is held back while it's quiet.
        self.heard_s = 0.0
        self.quiet: list[bytes] = []
        self.hang = 0.0
        self.sent_at_s = 0.0
        # Words MAI shows but hasn't settled, and the quiet sent after speech so it can.
        self.unsettled = ""
        self.tail_s = 0.0
        # A word the last delta may not have finished, and when the words now changing first showed.
        self.carry = ""
        self.shown_at: Optional[float] = None
        self.levels: deque[float] = deque(maxlen=NOISE_WINDOW_CHUNKS)

    def speech_threshold(self) -> float:
        """The level that counts as speech now: SPEECH_RMS, or higher in a noisy room."""
        if len(self.levels) < NOISE_MIN_CHUNKS:
            return SPEECH_RMS
        ordered = sorted(self.levels)
        floor = ordered[len(ordered) // 4]
        return min(SPEECH_RMS_MAX, max(SPEECH_RMS, NOISE_FACTOR * floor))

    def url(self) -> str:
        return MAI_GATEWAY_URL

    def headers(self, api_key: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {api_key}"}

    def subprotocols(self, api_key: str) -> Optional[list[str]]:
        return ["ai-gateway-transcription.v1", f"ai-gateway-auth.{api_key}"]

    async def opened(self, ws: Any) -> None:
        await ws.send(json.dumps({"type": "transcription-stream.start", "inputAudioFormat": {"type": "audio/pcm", "rate": MAI_RATE}}))
        self.started_at = time.monotonic()
        self.ready.set()

    def frame(self, pcm: bytes) -> bytes:
        return self.upsample(pcm)

    def feed(self, pcm: bytes) -> None:
        """Sends speech (with a little before and after it), then the quiet after it until MAI
        has settled what was said; holds the rest of the silence back."""
        seconds = len(pcm) / BYTES_PER_SECOND
        self.heard_s += seconds
        level = speech_level(pcm)
        loud = level >= self.speech_threshold()
        self.levels.append(level)
        if loud:
            self.tail_s = 0.0
        settling = self.unsettled.strip() != "" and self.tail_s < SETTLE_TAIL_S - 1e-6
        send = loud or self.hang > 1e-6 or settling
        if not loud and self.hang <= 1e-6 and settling:
            self.tail_s += seconds
        self.hang = HANG_S if loud else self.hang - seconds
        if send:
            for held in self.quiet:
                super().feed(held)
            self.quiet.clear()
            super().feed(pcm)
            self.sent_at_s = self.heard_s
            return
        self.quiet.append(pcm)
        while len(self.quiet) > 1 and sum(len(p) for p in self.quiet) / BYTES_PER_SECOND > PRE_ROLL_S:
            self.quiet.pop(0)
        if self.heard_s - self.sent_at_s >= KEEPALIVE_S:
            super().feed(bytes(len(pcm)))
            self.sent_at_s = self.heard_s

    def billed_seconds(self) -> float:
        return self.fed_s

    def end_message(self, seq: int) -> dict[str, Any]:
        return {"type": "transcription-stream.audio-done"}

    def force_message(self) -> Optional[dict[str, Any]]:
        return None  # the gateway has no commit; MAI settles on its own

    def events(self, data: dict[str, Any]) -> list[dict[str, Any]]:
        """`transcript-delta` is newly settled text (it can end mid-word: "acuer" + "das");
        `transcript-partial` is only the still-changing end after it. Neither carries times, so
        a sentence ends where the audio fed so far ends."""
        kind = data.get("type")
        now = time.monotonic()
        # A stream reopened mid-call is given its offset after it was built: its first sentence starts there.
        self.last_end = max(self.last_end, self.offset_s)
        if kind == "transcript-delta":
            # A partial follows at once with whatever is still unsettled; none means all is.
            self.unsettled = ""
            settled = self._settle(data.get("delta") or "")
            if not settled:
                return []
            start, end = self.last_end, max(self.last_end, self.offset_s + self.heard_s)
            self.last_end = end
            event = {"kind": "final", "transcript": settled, "words": [], "start": start, "end": end, "timed": False}
            if self.shown_at is not None:
                event["settle_s"] = now - self.shown_at
            self.shown_at = now if self.carry.strip() else None
            return [event]
        if kind == "transcript-partial":
            self.unsettled = data.get("text") or ""
            text = (self.carry + (data.get("text") or "")).strip()
            if not text:
                return []
            if self.shown_at is None:
                self.shown_at = now
            end = max(self.last_end, self.offset_s + self.heard_s)
            return [{"kind": "partial", "transcript": text, "words": [], "start": self.last_end, "end": end, "timed": False}]
        if kind in ("transcript-final", "finish"):
            self.unsettled = ""
            # The whole item again: already sent as deltas; only a held last word is left.
            rest, self.carry = self.carry.strip(), ""
            out = []
            if rest:
                end = max(self.last_end, self.offset_s + self.heard_s)
                out.append({"kind": "final", "transcript": rest, "words": [], "start": self.last_end, "end": end, "timed": False})
                self.last_end = end
            if kind == "finish":
                out.append({"kind": "done"})
            return out
        if kind == "error":
            error = data.get("error")
            reason = error.get("message") if isinstance(error, dict) else str(error or "MAI error")
            return [{"kind": "error", "reason": reason}]
        return []

    def _settle(self, delta: str) -> str:
        """Settled text up to a whole word. The last word waits for the next delta, which may
        continue it, unless punctuation closes it."""
        text = self.carry + delta
        cut = len(text) if text[-1:] in ".,;:!?…" else text.rfind(" ")
        if cut <= 0:
            self.carry = text
            return ""
        settled, self.carry = text[:cut], text[cut:]
        return settled.strip()


@dataclass
class _Turn:
    """A side's turn being spoken, for turn reads (see TURN_GAP_S)."""

    key: int
    start_s: float  # its first chunk's speech
    audio_start_s: float  # its first chunk's audio
    last_end_s: float  # its last chunk's speech


class MaiChunkStream(LiveStream):
    """MAI-Transcribe-2 through OpenRouter, a request per chunk of speech instead of a streaming socket.

    The text of a sentence is final 0.75 s after it ends (the streaming session settles it 2 s after), at a fifth of the
    price, but nothing shows while someone is still talking: the client is told with `activity` events that a side is
    speaking, and its chunk is being transcribed, so it can show it. Finals come back in order, whichever request answers
    first. Chunking, hedging and the numbers behind them: live_chunker, openrouter_stt."""

    provider = "mai_chunks"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        # ISO code when the profile has one language, else MAI detects it per chunk. Set by ChannelSessions.
        self.hint: Optional[str] = None
        # The rep's transcription languages: text in a script none of them uses is dropped. Set by ChannelSessions.
        self.profile_languages: list[str] = []
        # The glossary's words as the transcriber should write them, when the company has that on. Set by ChannelSessions.
        self.phrases: list[str] = []
        # The key of the streaming route, the backup of a chunk the batch route refuses. Set by ChannelSessions.
        self.backup_key: Optional[str] = None
        # LIVE_STT_TURN_READS_ENABLED, and until when the other side was last heard speaking. Set by ChannelSessions.
        self.turn_reads = False
        self.others_speaking_until: Callable[[], Optional[float]] = lambda: None
        # The end of this side's last speech that counted (a closed chunk's, or now while one is announced).
        self.spoke_until_s: Optional[float] = None
        # The audio of the turn being spoken, kept from where its first chunk's audio begins (seconds since the side began).
        self._turn: Optional[_Turn] = None
        self._audio = bytearray()
        self._audio_from_s = 0.0
        self.turn_reads_sent = 0
        self.backup_chunks = 0
        self.backup_s = 0.0
        self.transcriber: Optional[OpenRouterTranscriber] = None
        self.cutter = ChunkCutter(offset_s=self.offset_s)
        self.sent_s = 0.0
        self.pending = 0
        self.active = False
        self.failures = 0
        self._seq = 0
        self._next = 0
        self._done: dict[int, Optional[dict[str, Any]]] = {}
        self._jobs: set[asyncio.Task] = set()
        self._drain_lock = asyncio.Lock()

    def billed_seconds(self) -> float:
        # Audio sent in requests, a hedged chunk twice.
        return self.sent_s

    async def _run(self, api_key: str) -> None:
        try:
            key = self.backup_key
            self.transcriber = OpenRouterTranscriber(
                api_key, language=self.hint, phrases=self.phrases,
                backup=(lambda pcm: mai_stream_once(pcm, key)) if key else None,
            )
            self.started_at = time.monotonic()
            self.ready.set()
            asyncio.create_task(self.transcriber.warm_up())
            while True:
                item = await self.queue.get()
                if item is None:
                    await self._close_chunk("end")
                    break
                if item == "force":
                    await self._close_chunk("force")
                    continue
                self.cutter.offset_s = self.offset_s
                self._keep_audio(item)
                chunks, _ = self.cutter.feed(item)
                for chunk in chunks:
                    self._submit(chunk)
                await self._set_active()
            if self._jobs:
                await asyncio.wait(self._jobs, timeout=FINISH_WAIT_S - 0.5)
            await self._set_active(False)
            await self.on_event(self, {"kind": "done"})
        except Exception as e:
            logger.error("%s %s stream failed: %s", self.provider, self.label, e)
            await self.on_event(self, {"kind": "error", "reason": str(e)})
        finally:
            for job in self._jobs:
                job.cancel()
            if self.transcriber:
                await self.transcriber.aclose()
            if self.ended_at is None:
                self.ended_at = time.monotonic()
            self.ready.set()
            self.finished.set()

    async def _close_chunk(self, trigger: str) -> None:
        self.cutter.offset_s = self.offset_s
        chunk, _ = self.cutter.flush(trigger)
        if chunk:
            self._submit(chunk)
        await self._set_active()

    @property
    def speaking_until_s(self) -> Optional[float]:
        """Until when this side was heard speaking: now while it speaks, else the end of its last chunk."""
        return self.cutter.speaking_until_s or self.spoke_until_s

    def _keep_audio(self, pcm: bytes) -> None:
        """The audio a turn read may need: a turn is TURN_MAX_S of speech at most, so a little more than that."""
        if not self.turn_reads:
            return
        self._audio.extend(pcm)
        kept_until_s = self._audio_from_s + len(self._audio) / BYTES_PER_SECOND
        excess = int((kept_until_s - TURN_MAX_S - 2.0 - self._audio_from_s) * BYTES_PER_SECOND)
        excess -= excess % 2
        if excess > 0:
            del self._audio[:excess]
            self._audio_from_s += excess / BYTES_PER_SECOND

    def _turn_audio(self, chunk: Chunk) -> tuple[bytes, _Turn, bool]:
        """What to send for this chunk, its turn, and whether that is the turn's audio up to here (the chunk goes on the
        side's turn) rather than the chunk alone (it begins one)."""
        turn = self._turn
        others = self.others_speaking_until()
        if (
            turn is not None
            and chunk.start_s - turn.last_end_s < TURN_GAP_S
            and chunk.end_s - turn.start_s <= TURN_MAX_S
            and (others is None or others <= turn.start_s)
        ):
            start = int((turn.audio_start_s - self.offset_s - self._audio_from_s) * BYTES_PER_SECOND)
            end = start + int((chunk.audio_start_s - turn.audio_start_s) * BYTES_PER_SECOND) + len(chunk.pcm)
            start -= start % 2
            end -= end % 2
            if start >= 0 and end <= len(self._audio):
                turn.last_end_s = chunk.end_s
                return bytes(self._audio[start:end]), turn, True
        self._turn = _Turn(key=self._seq, start_s=chunk.start_s, audio_start_s=chunk.audio_start_s, last_end_s=chunk.end_s)
        return chunk.pcm, self._turn, False

    def _submit(self, chunk: Chunk) -> None:
        seq = self._seq
        self.spoke_until_s = max(self.spoke_until_s or 0.0, chunk.end_s)
        pcm, turn, whole = self._turn_audio(chunk) if self.turn_reads else (chunk.pcm, None, False)
        self._seq += 1
        self.pending += 1
        job = asyncio.create_task(self._transcribe(seq, chunk, time.monotonic(), pcm, turn, whole))
        self._jobs.add(job)
        job.add_done_callback(self._jobs.discard)

    async def _transcribe(
        self,
        seq: int,
        chunk: Chunk,
        closed_at: float,
        pcm: Optional[bytes] = None,
        turn: Optional[_Turn] = None,
        whole: bool = False,
    ) -> None:
        event: Optional[dict[str, Any]] = None
        failed = False
        pcm = chunk.pcm if pcm is None else pcm
        try:
            result = await self.transcriber.transcribe(pcm)  # type: ignore[union-attr]
            self.sent_s += len(pcm) / BYTES_PER_SECOND * result.requests
            if whole:
                self.turn_reads_sent += 1
            if result.backup:
                self.backup_chunks += 1
                self.backup_s += chunk.seconds
            self.failures = 0
            text = without_foreign_script(result.text, self.profile_languages)
            if text != result.text:
                logger.info("%s %s: dropped text in a script the rep does not speak: %r", self.provider, self.label, result.text[:120])
            if text:
                waited = time.monotonic() - closed_at + (self.cutter.pause_s if chunk.trigger == "pause" else 0.0)
                event = {
                    "kind": "final",
                    "transcript": text,
                    "words": [],
                    "start": turn.start_s if whole and turn else chunk.start_s,
                    "end": chunk.end_s,
                    "timed": False,
                    "settle_s": waited,
                    # Which turn it reads; a turn read's text replaces the side's text from the turn's start.
                    "turn": turn.key if turn else None,
                    **({"replace_from": turn.start_s} if whole and turn else {}),
                }
                if result.backup:
                    logger.info("%s %s: a refused chunk was answered by the streaming route (%.1fs)", self.provider, self.label, result.latency_s)
                elif result.hedged:
                    logger.info("%s %s: a slow chunk request was answered by its second (%.1fs)", self.provider, self.label, result.latency_s)
        except TranscriptionError as e:
            self.sent_s += len(pcm) / BYTES_PER_SECOND
            self.failures += 1
            failed = self.failures >= MAX_CHUNK_FAILURES
            logger.warning("%s %s: %.1fs of speech lost, no request answered: %s", self.provider, self.label, chunk.seconds, e)
        except asyncio.CancelledError:
            raise
        self.pending -= 1
        self._done[seq] = event
        await self._drain()
        await self._set_active()
        if failed:
            await self.on_event(self, {"kind": "error", "reason": f"{MAX_CHUNK_FAILURES} chunks in a row could not be transcribed"})

    async def _drain(self) -> None:
        """Finals leave in the order their chunks were spoken, however the requests finished."""
        async with self._drain_lock:
            while self._next in self._done:
                event = self._done.pop(self._next)
                self._next += 1
                turn = event.get("turn") if event else None
                if turn is not None and any(later and later.get("turn") == turn for later in self._done.values()):
                    continue  # a later read of the same turn is in, and has all of its words
                if event:
                    await self.on_event(self, event)

    async def _set_active(self, active: Optional[bool] = None) -> None:
        """`activity`: someone is speaking on this side, or what they said is still being transcribed."""
        now = self.cutter.announced or self.pending > 0 if active is None else active
        if now != self.active:
            self.active = now
            await self.on_event(self, {"kind": "activity", "active": now})


STREAMS: dict[str, type[LiveStream]] = {
    "speechmatics": SpeechmaticsStream,
    "deepgram": DeepgramStream,
    "mai": MaiStream,
    "mai_chunks": MaiChunkStream,
}
# How long a provider's session may last before a side moves to a fresh one.
SESSION_LIMITS_S = {"mai": MAI_SESSION_S}


class ChannelSessions:
    """Both sides of a call, each in its own stream: Deepgram, or Speechmatics with language
    checks when the profile has a language Deepgram can't transcribe."""

    def __init__(
        self,
        client_ws: Any,
        *,
        labels: list[str],
        language: str,
        profile_languages: Optional[list[str]],
        glossary: list[dict],
        detect: bool,
        user_id: Optional[str] = None,
        service: str = "live",
        echo_cancel: bool = False,
        echo_raise: bool = True,
        capture_id: Optional[str] = None,
        phrases: bool = False,
        voices: bool = True,
        turn_reads: bool = False,
    ) -> None:
        self.client = client_ws
        # LIVE_STT_TURN_READS_ENABLED (mai_chunks only): see TURN_GAP_S.
        self.turn_reads = turn_reads
        # The call's own recording, for the whole-call transcription its memo gets (live_recording.py).
        from app.services.live_recording import CallRecorder

        self.recorder = CallRecorder.for_session(user_id, capture_id, labels)
        # A meeting heard through speakers: the call is taken out of the rep's mic before it is transcribed.
        self.echo: Optional[Any] = None
        if echo_cancel and "rep" in labels and "prospect" in labels:
            try:
                from app.services.echo_canceller import EchoCanceller

                self.echo = EchoCanceller() if echo_raise else EchoCanceller(max_gain=1)
            except Exception:
                # Never at the cost of the call: without it the mic is transcribed as it arrives.
                logger.exception("Live channels: echo canceller unavailable, transcribing the mic as it is")
        self.clock: Optional[StreamClock] = StreamClock() if "rep" in labels and "prospect" in labels else None
        self.user_id = user_id
        self.labels = labels
        self.profile = normalize_stt_languages(profile_languages)
        self.keys = {
            "speechmatics": settings.SPEECHMATICS_API_KEY
            or os.environ.get("SPEECHMATICS_API_KEY")
            or os.environ.get("SPEECHNATICS_API_KEY"),
            "deepgram": settings.DEEPGRAM_API_KEY,
            "mai": settings.AI_GATEWAY_API_KEY,
            "mai_chunks": settings.OPENROUTER_API_KEY,
        }
        rule = live_provider(self.profile)
        # LIVE_STT_PROVIDER tries a provider on every call; the profile's rule is the comparison.
        forced = (settings.LIVE_STT_PROVIDER or "").strip().lower()
        self.provider = forced if forced in STREAMS and self.keys.get(forced) else rule
        if forced and self.provider != forced:
            logger.error("Live STT: %s is set but cannot run (unknown or no key); this call uses %s", forced, self.provider)
        start_language, start_domain = session_language(language, self.profile)
        self.detect = (
            detect
            and self.provider == "speechmatics"
            and bool(settings.DEEPGRAM_API_KEY)
            and needs_detection(self.profile, start_language, start_domain)
        )
        self.vocab = GlossaryService().format_for_speechmatics(glossary) if glossary else []
        self.terms = glossary_terms(self.vocab)
        self.sounds = glossary_sounds(self.terms)
        # LIVE_STT_PHRASES_ENABLED: the glossary's words also go to the transcriber itself (mai_chunks only).
        self.phrases = [v["content"] for v in self.vocab[:MAX_KEYTERMS] if v.get("content")] if phrases else []
        self.sides = {label: SideLanguage(start_language, start_domain) for label in labels}
        self.buffers = {label: PcmBuffer() for label in labels}
        self.active: dict[str, LiveStream] = {}
        self.streams: list[LiveStream] = []
        self.checks: set[asyncio.Task] = set()
        self.send_lock = asyncio.Lock()
        self.closing = False
        # The other provider on the same audio, for the call's report only.
        other = rule if rule != self.provider else ("speechmatics" if self.provider == "deepgram" else "deepgram")
        self.shadow_provider = other if settings.LIVE_COMPARE_STT and self.keys[other] else None
        providers = [self.provider] + ([self.shadow_provider] if self.shadow_provider else [])
        self.report = LiveReport(labels, providers=providers, service=service)
        self.shadows: dict[str, LiveStream] = {}
        # Streams replaced by a fresh session of the same provider: their last results still count.
        self.retiring: set[LiveStream] = set()
        self.recoveries: dict[str, int] = {label: 0 for label in labels}
        # Sides whose words stopped coming back (the speech-to-text provider refused or failed): the client says the
        # transcript is paused until that side settles words again.
        self.stalled: set[str] = set()
        # Who is speaking on the call side, from their voices (live_voices). Gone with the call.
        self.voices: Optional[VoiceBook] = None
        self.voice_lock = asyncio.Lock()
        # A phone call has one person on the other side: only a meeting tells voices apart.
        if voices and "prospect" in labels:
            if voice_embedder().available():
                self.voices = VoiceBook()
            else:
                logger.warning("Live voices: the speaker model is not at %s", voice_embedder().path)

    async def run(self) -> None:
        await self._send({"type": "connected", "model": "realtime", "mode": "copilot_channels", "provider": self.provider})
        if not self.keys[self.provider]:
            await self._send({"type": "Error", "provider": self.provider, "error": f"{self.provider} API key not configured"})
            return
        logger.info(
            "Live channels: %s on %s in %s (language checks %s, profile %s)",
            self.labels,
            self.provider,
            self.sides[self.labels[0]].language,
            "on" if self.detect else "off",
            self.profile,
        )
        for label in self.labels:
            side = self.sides[label]
            self.active[label] = self._open(label, side.language, side.domain, offset_s=0.0)
            if self.shadow_provider:
                shadow = STREAMS[self.shadow_provider](
                    label, side.language, side.domain, vocab=self.vocab, offset_s=0.0, on_event=self._on_shadow
                )
                shadow.start(self.keys[self.shadow_provider] or "")
                self.shadows[label] = shadow
        limit = SESSION_LIMITS_S.get(self.provider)
        if limit:
            for label in self.labels:
                task = asyncio.create_task(self._roll_over(label, limit))
                self.checks.add(task)
                task.add_done_callback(self.checks.discard)
        live_activity.session_started(self.user_id)
        try:
            await self._read_client()
        finally:
            try:
                await self._finish()
            finally:
                live_activity.session_ended(self.user_id)
                if self.recorder is not None:
                    # After the client is gone: storing the call never holds up its live transcript.
                    asyncio.create_task(self._store_recording())

    async def _store_recording(self) -> None:
        from app.deps import get_supabase

        try:
            await self.recorder.finish(get_supabase())  # type: ignore[union-attr]
        except Exception:
            logger.exception("Live recording: storing the call failed")

    async def _roll_over(self, label: str, limit: float) -> None:
        """Moves a side to a fresh session before the provider ends it, without a gap."""
        while not self.closing:
            await asyncio.sleep(limit)
            if self.closing:
                return
            old = self.active[label]
            side = self.sides[label]
            fresh = self._open(label, side.language, side.domain, offset_s=self.report.heard(label))
            self.active[label] = fresh
            self.retiring.add(old)
            old.end()
            logger.info("Live channels: %s moved to a fresh %s session at %.0fs", label, self.provider, fresh.offset_s)

    def _others_speaking_until(self, label: str) -> Optional[float]:
        """Until when anyone on the other sides of the call was last heard speaking (their chunked streams only)."""
        times = [
            t
            for other, stream in self.active.items()
            if other != label and isinstance(stream, MaiChunkStream) and (t := stream.speaking_until_s) is not None
        ]
        return max(times) if times else None

    def _language_hint(self) -> Optional[str]:
        """A profile with one language tells the transcriber which; with several, it detects per chunk."""
        return self.profile[0] if len(self.profile) == 1 else None

    def _open(self, label: str, language: str, domain: Optional[str], *, offset_s: float) -> LiveStream:
        stream = STREAMS[self.provider](label, language, domain, vocab=self.vocab, offset_s=offset_s, on_event=self._on_stream)
        if isinstance(stream, MaiChunkStream):
            stream.hint = self._language_hint()
            stream.profile_languages = list(self.profile)
            stream.phrases = list(self.phrases)
            stream.turn_reads = self.turn_reads
            stream.others_speaking_until = lambda: self._others_speaking_until(label)
            stream.backup_key = (settings.AI_GATEWAY_API_KEY or None) if settings.LIVE_STT_STREAM_BACKUP else None
        stream.start(self.keys[self.provider] or "")
        self.streams.append(stream)
        return stream

    async def _read_client(self) -> None:
        while True:
            msg = await self.client.receive()
            if msg["type"] == "websocket.disconnect":
                return
            text = msg.get("text")
            if not text:
                continue
            try:
                data = json.loads(text)
            except ValueError:
                continue
            kind = data.get("type") or data.get("message")
            channel = data.get("channel")
            if kind == "AddChannelAudio" and channel in self.active and isinstance(data.get("data"), str):
                try:
                    pcm = base64.b64decode(data["data"])
                except ValueError:
                    continue
                self.report.audio(channel, len(pcm))
                if self.clock is not None:
                    # Both sides on the mic's clock, for everything downstream (see StreamClock).
                    if channel == "rep":
                        pcm = self.clock.mic(pcm)
                    elif channel == "prospect":
                        pcm = self.clock.call(pcm)
                if self.echo is not None:
                    try:
                        if channel == "prospect":
                            self.echo.call(pcm)
                        elif channel == "rep":
                            # The mic comes out cleaned a moment later, once the call audio for it has arrived.
                            pcm = self.echo.mic(pcm)
                            if not pcm:
                                continue
                    except Exception:
                        # Never at the cost of the call: the rest of the mic goes out as it arrives.
                        logger.exception("Live channels: echo canceller failed, turned off for this call")
                        self.echo = None
                self.buffers[channel].append(pcm)
                if self.recorder is not None:
                    self.recorder.write(channel, pcm)
                self.active[channel].feed(pcm)
                if channel in self.shadows:
                    self.shadows[channel].feed(pcm)
            elif kind in ("Finalize", "ForceEndOfUtterance"):
                for label in [channel] if channel in self.active else list(self.active):
                    self.active[label].force_end()
            elif kind == "ClientReport":
                self.report.from_client(data)
            elif kind in ("VoiceMerge", "VoiceMove"):
                await self._correct_voices(data)
            elif kind == "Voices":
                await self._voices_on(bool(data.get("on")))
            elif kind == "CloseStream":
                return

    async def _finish(self) -> None:
        self.closing = True
        if self.echo is not None and "rep" in self.active:
            # The mic still held back for its call audio goes out before the stream ends.
            try:
                rest = self.echo.flush()
            except Exception:
                logger.exception("Live channels: echo canceller failed at the end")
                rest = b""
            if rest:
                self.buffers["rep"].append(rest)
                self.active["rep"].feed(rest)
            logger.info("Live channels: echo canceller %s", self.echo.stats)
        if self.clock is not None and self.clock.filled_s:
            logger.info("Live channels: the call was %.1f s short of the mic's clock, put back as silence", self.clock.filled_s)
        for stream in [*self.active.values(), *self.shadows.values()]:
            stream.end()
        current = list(self.active.values())
        try:
            await asyncio.wait_for(asyncio.gather(*(s.finished.wait() for s in current)), FINISH_WAIT_S)
        except asyncio.TimeoutError:
            logger.warning("Live channels: a stream did not finish in %ss", FINISH_WAIT_S)
        if self.shadows:
            await asyncio.wait({s.task for s in self.shadows.values() if s.task}, timeout=3.0)
        for task in self.checks:
            task.cancel()
        try:
            await self._send({"type": "EndOfTranscript"})
        except Exception:
            pass
        for stream in [*self.streams, *self.shadows.values()]:
            if stream.task and not stream.task.done():
                stream.task.cancel()
            seconds = stream.billed_seconds()
            if seconds:
                # Fire and forget: the ledger writes in a thread, other calls keep streaming.
                tier = "enhanced" if stream.provider == "speechmatics" else ""
                record_stt_usage(stream.provider, "realtime", seconds, channels=1, tier=tier)
            if isinstance(stream, MaiStream):
                logger.info("Live channels: %s sent %.0fs of %.0fs to MAI", stream.label, stream.fed_s, stream.heard_s)
            if isinstance(stream, MaiChunkStream):
                logger.info("Live channels: %s sent %.0fs of audio in requests for %.0fs heard (OpenRouter MAI chunks)", stream.label, stream.sent_s, stream.fed_s)
        self.report.log(self.user_id, {label: side.language for label, side in self.sides.items()})

    async def _send(self, payload: dict[str, Any]) -> None:
        async with self.send_lock:
            await self.client.send_json(payload)

    async def _on_shadow(self, stream: LiveStream, event: dict[str, Any]) -> None:
        if event["kind"] in ("partial", "final") and event.get("end") is not None and (event.get("transcript") or "").strip():
            self.report.result(
                stream.provider,
                stream.label,
                final=event["kind"] == "final",
                start=event.get("start"),
                end=event["end"],
                text=apply_glossary(event.get("transcript") or "", self.terms, self.sounds),
                timed=event.get("timed", True),
                settle_s=event.get("settle_s"),
            )
        elif event["kind"] == "error":
            logger.warning("Live comparison %s %s stopped: %s", stream.provider, stream.label, event.get("reason"))

    async def _on_stream(self, stream: LiveStream, event: dict[str, Any]) -> None:
        if self.active.get(stream.label) is not stream and stream not in self.retiring:
            return  # replaced by a stream in the side's real language
        kind = event["kind"]
        if kind in ("partial", "final"):
            transcript = apply_glossary(event.get("transcript") or "", self.terms, self.sounds)
            words = event.get("words") or []
            if not transcript and not words:
                return
            final = kind == "final"
            if final and transcript.strip():
                # A stream that settles words works again: its side's failures count from zero.
                self.recoveries[stream.label] = 0
                if stream.label in self.stalled:
                    self.stalled.discard(stream.label)
                    await self._send({"type": "TranscriptionResumed", "audio_channel": stream.label})
            payload: dict[str, Any] = {
                "type": "Results",
                "provider": stream.provider,
                "is_final": final,
                "channel": {"alternatives": [{"transcript": transcript, "confidence": 0.99 if final else 0.5}]},
                "audio_channel": stream.label,
                "language": stream.language,
            }
            if words:
                payload["words"] = words
            if event.get("start") is not None:
                payload["start"] = event["start"]
                payload["end"] = event.get("end", event["start"])
            if final and event.get("replace_from") is not None:
                # A turn read: its text is the turn's from its start, so the side's text from there is dropped first.
                await self._send({"type": "ChannelReset", "audio_channel": stream.label, "from": event["replace_from"], "reason": "turn"})
            await self._send(payload)
            if "end" in payload:
                self.report.result(
                    stream.provider,
                    stream.label,
                    final=final,
                    start=payload["start"],
                    end=payload["end"],
                    text=transcript,
                    timed=event.get("timed", True) and payload["end"] > stream.live_from_s,
                    settle_s=event.get("settle_s"),
                )
            if final and transcript.strip() and "start" in payload:
                self._after_final(stream.label, payload["start"], payload["end"])
                if stream.label == "prospect" and self.voices is not None:
                    task = asyncio.create_task(self._tell_voice(payload["start"], payload["end"]))
                    self.checks.add(task)
                    task.add_done_callback(self.checks.discard)
        elif kind == "activity":
            await self._send({"type": "Speaking", "audio_channel": stream.label, "active": bool(event.get("active"))})
        elif kind == "utterance_end":
            await self._send(
                {
                    "type": "EndOfUtterance",
                    "forced": event.get("forced", False),
                    "start_time": event.get("start"),
                    "end_time": event.get("end"),
                    "audio_channel": stream.label,
                }
            )
        elif kind == "error":
            reason = event.get("reason") or "Unknown error"
            logger.error("%s %s error: %s", stream.provider, stream.label, reason)
            if stream.label not in self.stalled:
                self.stalled.add(stream.label)
                await self._send({"type": "TranscriptionPaused", "audio_channel": stream.label})
            if self._recoverable(stream):
                # The side keeps going on a fresh stream; the client hears of it only if that fails too.
                task = asyncio.create_task(self._recover(stream, reason))
                self.checks.add(task)
                task.add_done_callback(self.checks.discard)
                return
            await self._send({"type": "Error", "provider": stream.provider, "error": reason})
        elif kind == "warning":
            logger.warning("%s %s warning: %s", stream.provider, stream.label, event.get("reason"))

    async def _tell_voice(self, start: float, end: float) -> None:
        """Whose voice a final of the call side is, sent after the text so the text never waits for it. A piece too short to
        hold a voice says nothing."""
        pcm, _ = self.buffers["prospect"].slice(start, end)
        async with self.voice_lock:
            if self.voices is None:
                return
            try:
                print_ = await asyncio.to_thread(voice_embedder().embed, pcm)
                if print_ is None:
                    return
                heard = self.voices.hear(start, print_, min(len(pcm) / BYTES_PER_SECOND, MAX_SPEECH_S))
            except Exception:
                # Never at the cost of the call: it goes on without telling the voices apart.
                logger.exception("Live voices: failed, turned off for this call")
                self.voices = None
                return
        await self._send({"type": "Voice", "audio_channel": "prospect", "start": start, "voice": heard.voice, "sure": heard.sure})
        for earlier in heard.moved:
            await self._send({"type": "Voice", "audio_channel": "prospect", "start": earlier, "voice": heard.voice, "sure": True})

    async def _voices_on(self, on: bool) -> None:
        """The rep switched the call to a meeting (voices told apart from now on) or to a phone call (no longer)."""
        async with self.voice_lock:
            if not on:
                self.voices = None
            elif self.voices is None and "prospect" in self.buffers and voice_embedder().available():
                self.voices = VoiceBook()

    async def _correct_voices(self, data: dict[str, Any]) -> None:
        """The rep merged two voices or moved a line to another, in the client: the call's voices learn from it."""
        async with self.voice_lock:
            if self.voices is None:
                return
            if data.get("type") == "VoiceMerge":
                keep, drop = data.get("keep"), data.get("drop")
                if isinstance(keep, int) and isinstance(drop, int):
                    self.voices.merge(keep, drop)
                return
            # The lines of one paragraph, all to voice `voice`, or all to one new voice when it is None.
            starts = data.get("starts") if isinstance(data.get("starts"), list) else [data.get("start")]
            voice = data.get("voice")
            if voice is not None and not isinstance(voice, int):
                return
            for start in starts:
                if not isinstance(start, (int, float)) or isinstance(start, bool):
                    continue
                now = self.voices.move(float(start), voice)
                if now is not None:
                    voice = now
                    await self._send({"type": "Voice", "audio_channel": "prospect", "start": start, "voice": now, "sure": True})

    def _after_final(self, label: str, start: float, end: float) -> None:
        side = self.sides[label]
        side.add_final(start, end)
        if self.detect and side.due():
            side.checking = True
            task = asyncio.create_task(self._check(label))
            self.checks.add(task)
            task.add_done_callback(self.checks.discard)

    async def _check(self, label: str) -> None:
        side = self.sides[label]
        span = side.window()
        if span is None:
            side.checked(False)
            return
        pcm, _ = self.buffers[label].slice(max(0.0, span[0] - 0.2), span[1] + 0.2)
        try:
            from app.services.deepgram_batch import DeepgramBatchService

            code, confidence = await DeepgramBatchService().detect_pcm_language(
                pcm, languages=detection_languages(self.profile)
            )
        except Exception as e:
            logger.warning("Live language check failed for %s: %s", label, e)
            side.checked(False)
            return
        logger.info("Live language %s: %s (%.2f) over %.1fs, stream %s", label, code, confidence, len(pcm) / BYTES_PER_SECOND, side.language)
        target = side.switch_to(code, confidence)
        # While the side's language was unknown, restart from its first word; later, from this speech.
        from_s = self.buffers[label].start_s if side.opening else span[0]
        side.checked(confidence >= SWITCH_CONFIDENCE)
        if target:
            await self._restart(label, target, from_s)

    def _recoverable(self, stream: LiveStream) -> bool:
        return not self.closing and self.active.get(stream.label) is stream and self.recoveries.get(stream.label, MAX_RECOVERIES) < MAX_RECOVERIES

    async def _recover(self, failed: LiveStream, reason: str) -> None:
        """A side's stream died mid-call: reopen it and replay what it had not yet settled, until it holds or the
        attempts run out (then the client is told, as before)."""
        label = failed.label
        while self._recoverable(failed):
            attempt = self.recoveries[label]
            self.recoveries[label] = attempt + 1
            await asyncio.sleep(RECOVER_BACKOFF_S[min(attempt, len(RECOVER_BACKOFF_S) - 1)])
            if self.closing or self.active.get(label) is not failed:
                return
            side = self.sides[label]
            settled = side.spans[-1][1] if side.spans else 0.0
            from_s = max(self.buffers[label].start_s, settled - RECOVER_OVERLAP_S)
            logger.warning("Live channels: %s %s stream stopped (%s): reopening from %.1fs (attempt %d of %d)", label, failed.provider, reason, from_s, attempt + 1, MAX_RECOVERIES)
            await self._restart(label, side.language, from_s)
            if self.active.get(label) is not failed:
                return
        if not self.closing and self.active.get(label) is failed:
            await self._send({"type": "Error", "provider": failed.provider, "error": reason})

    async def _restart(self, label: str, code: str, from_s: float) -> None:
        language, domain = session_language(code, self.profile)
        old = self.active[label]
        # Connect first: until the new stream is ready the old one keeps transcribing,
        # and if it can't start, nothing changes.
        stream = self._open(label, language, domain, offset_s=0.0)
        try:
            await asyncio.wait_for(stream.ready.wait(), FINISH_TIMEOUT_S)
        except asyncio.TimeoutError:
            pass
        if self.closing or stream.finished.is_set() or stream.started_at is None or self.active.get(label) is not old:
            stream.end()
            logger.warning("Live language %s: could not start %s, staying in %s", label, language, old.language)
            return
        replay, replay_from = self.buffers[label].slice(from_s)
        stream.offset_s = replay_from
        stream.live_from_s = self.report.heard(label)
        for i in range(0, len(replay), REPLAY_CHUNK_BYTES):
            stream.feed(replay[i : i + REPLAY_CHUNK_BYTES])
        # Same tick as the replay: new audio lands after it, in order.
        self.active[label] = stream
        self.sides[label].restarted(language, domain, replay_from)
        self.report.restarted(label, language, replay_from)
        old.end()
        logger.info("Live language %s: restarted in %s from %.1fs", label, language, replay_from)
        await self._send({"type": "ChannelReset", "audio_channel": label, "from": replay_from, "language": language})
