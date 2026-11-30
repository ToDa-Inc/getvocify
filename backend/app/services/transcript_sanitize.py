"""Post-STT repair: deterministic aliases, then Gemini turn/ASR repair.

The LLM may respell allowed entities and reassign obvious speaker flips.
It must not summarize, invent, or replace a spoken name with the CRM name
(Jean stays Jean even if the contact page is Eneritz).
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

from app.services.session_entities import (
    EntityTerm,
    build_page_terms,
    format_terms_for_llm,
    merge_terms,
    terms_from_existing_values,
    terms_from_glossary,
)
from app.services.transcript_turns import (
    merge_consecutive_turns,
    normalize_diarized_transcript,
    normalize_speaker,
    parse_transcript_turns,
    serialize_transcript_turns,
)

logger = logging.getLogger(__name__)

TWO_PARTY_SOURCES = frozenset({"hubspot_call", "vocify_call"})


def is_two_party_source(source: Optional[str]) -> bool:
    return (source or "").strip() in TWO_PARTY_SOURCES


def speakers_are_verified(stt_meta: Optional[dict[str, Any]]) -> bool:
    """Channel-separated capture (desktop mic vs meeting audio) already knows who the rep is."""
    return isinstance(stt_meta, dict) and stt_meta.get("speakers") == "channels"


def keep_verified_speakers(before: str, after: str) -> str:
    """Accept text repairs from a later pass but never its speaker changes."""
    old = parse_transcript_turns(before)
    new = parse_transcript_turns(after)
    if len(old) != len(new):
        return before
    return serialize_transcript_turns(
        [{"speaker": o.get("speaker"), "text": n.get("text")} for o, n in zip(old, new)]
    )


def extraction_complete_update(extraction: dict[str, Any], processed_at: str) -> dict[str, Any]:
    """Persist fields + note. The transcript is stored before extraction starts, not here."""
    return {
        "status": "pending_review",
        "extraction": extraction,
        "processed_at": processed_at,
        "processing_started_at": None,
    }

_STOP = frozenset(
    {
        "a",
        "an",
        "and",
        "at",
        "con",
        "de",
        "el",
        "en",
        "hey",
        "hola",
        "in",
        "is",
        "la",
        "las",
        "los",
        "no",
        "of",
        "ok",
        "on",
        "or",
        "para",
        "por",
        "si",
        "the",
        "to",
        "un",
        "una",
        "y",
        "yes",
    }
)


@dataclass
class SanitizeResult:
    text: str
    replacements: list[tuple[str, str]] = field(default_factory=list)


def _alias_ok(alias: str, canonical: str) -> bool:
    a = alias.strip()
    if not a or a.lower() == canonical.lower():
        return True
    if a.lower() in _STOP:
        return False
    return len(a) >= 3


def _word_pattern(alias: str) -> re.Pattern[str]:
    escaped = re.escape(alias)
    return re.compile(rf"(?<!\w){escaped}(?!\w)", re.IGNORECASE)


def sanitize_transcript(text: str, terms: Iterable[EntityTerm]) -> SanitizeResult:
    """Replace known mishears and normalize casing. Leave everything else alone."""
    if not text:
        return SanitizeResult(text=text or "")

    replacements: list[tuple[str, str]] = []
    pairs: list[tuple[str, str]] = []
    for term in terms:
        if not term.canonical:
            continue
        for alias in (*term.aliases, term.canonical):
            if not _alias_ok(alias, term.canonical):
                continue
            pairs.append((alias, term.canonical))

    pairs.sort(key=lambda p: len(p[0]), reverse=True)
    seen_alias: set[str] = set()
    out = text
    for alias, canonical in pairs:
        key = alias.lower()
        if key in seen_alias:
            continue
        seen_alias.add(key)
        pattern = _word_pattern(alias)
        next_text, n = pattern.subn(canonical, out)
        if n and next_text != out:
            replacements.append((alias, canonical))
            out = next_text
    return SanitizeResult(text=out, replacements=replacements)


def collect_sanitize_terms(
    glossary: Optional[list[dict[str, Any]]] = None,
    existing_values: Optional[dict[str, Any]] = None,
    extra_names: Optional[list[str]] = None,
) -> list[EntityTerm]:
    """Glossary + CRM/page names (contact, company, deal) + caller. `extra_names` is positional, as
    role_hints_from_context reads it: the salesperson's name, then the company they sell for. The salesperson goes in
    as the caller, never as one more person the call could be with."""
    extras = list(extra_names or [])
    return merge_terms(
        terms_from_glossary(glossary),
        terms_from_existing_values(existing_values),
        build_page_terms(
            caller_name=extras[0] if extras else None,
            seller_company=extras[1] if len(extras) > 1 else None,
            extra_names=[n for n in extras[2:] if n],
        ),
    )


def role_hints_from_context(
    existing_values: Optional[dict[str, Any]] = None,
    extra_names: Optional[list[str]] = None,
) -> dict[str, str]:
    contacts = (existing_values or {}).get("contacts") or {}
    companies = (existing_values or {}).get("companies") or {}
    deals = (existing_values or {}).get("deals") or {}
    # Positional: the salesperson's name, then their company (either may be missing).
    extras = list(extra_names or [])
    contact = f"{contacts.get('firstname') or ''} {contacts.get('lastname') or ''}".strip()
    return {
        "rep_name": str(extras[0] or "") if extras else "",
        "seller_company": str(extras[1] or "") if len(extras) > 1 else "",
        "contact_name": contact,
        "company_name": str(companies.get("name") or ""),
        "deal_name": str(deals.get("dealname") or deals.get("name") or ""),
    }


def _fold_text(value: str) -> str:
    nfkd = unicodedata.normalize("NFKD", value or "")
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch)).lower()


def _first_token(value: str) -> str:
    parts = (value or "").strip().split()
    return parts[0] if parts else ""


def _has_word(blob: str, word: str) -> bool:
    token = _fold_text(word)
    if not token or len(token) < 3:
        return False
    return bool(re.search(rf"\b{re.escape(token)}\b", blob))


def _names_overlap(a: str, b: str) -> bool:
    """toni↔antoni, dani↔danny. Do not treat Maria as a match for Mariana unless equal."""
    x, y = _fold_text(a), _fold_text(b)
    if not x or not y or min(len(x), len(y)) < 3:
        return False
    if x == y:
        return True
    shorter, longer = (x, y) if len(x) <= len(y) else (y, x)
    if len(shorter) < 4:
        return longer.startswith(shorter) or shorter in longer
    return shorter in longer


_SOY_NAME = re.compile(r"\b(?:soy|me llamo)\s+([a-z]{3,})\b")
_REP_PITCH = (
    r"\bfundador(?:a)?(?:\s+de)?\b",
    r"\bte llamo\b",
    r"\bte estoy llamando\b",
    r"\bpara darte contexto\b",
    r"\babr[ií] el mercado\b",
)
_PROSPECT_REPLY = (
    r"\bqui[eé]n dices que eres",
    r"\bno te estoy escuchando",
    r"\bno s[eé] qui[eé]n",
    r"\bno,? la verdad,? no",
    r"\bno te ubico",
    r"\bd[ií]game qu[eé] necesitas",
    r"\bqu[eé] necesitas\b",
)


def _rep_turn_score(text: str, roles: dict[str, str]) -> int:
    blob = _fold_text(text)
    if not blob:
        return 0
    score = 0
    rep_first = _first_token(roles.get("rep_name") or "")
    contact_first = _first_token(roles.get("contact_name") or "")
    seller = roles.get("seller_company") or ""

    spoken = _SOY_NAME.search(blob)
    if spoken:
        name = spoken.group(1)
        if contact_first and _names_overlap(name, contact_first):
            score -= 2
        elif _names_overlap(name, rep_first) or re.search(r"\bfundador", blob):
            score += 3
        else:
            score += 2

    if contact_first:
        folded_c = _fold_text(contact_first)
        if re.search(rf"^hola,?\s+{re.escape(folded_c)}\b", blob):
            score += 2
        if re.search(rf"\byo,?\s+{re.escape(folded_c)}\b", blob):
            score -= 3

    if seller and _has_word(blob, seller) and re.search(r"\b(?:soy|fundador|fundadora|startup)\b", blob):
        score += 2
    for pat in _REP_PITCH:
        if re.search(pat, blob, re.IGNORECASE):
            score += 2
            break
    for pat in _PROSPECT_REPLY:
        if re.search(pat, blob, re.IGNORECASE):
            score -= 2
            break
    return score


def rep_voice_score(text: str) -> int:
    """How much a stretch of speech sounds like the sales rep (introduces themselves, pitches) and not the contact."""
    return _rep_turn_score(text, {})


def collapse_extra_speakers(transcript: str, max_parties: int = 2) -> str:
    """Keep the two longest speakers; fold the rest into the shorter kept side."""
    if max_parties < 2:
        return transcript
    turns = parse_transcript_turns(transcript)
    labeled = [t for t in turns if normalize_speaker(t.get("speaker"))]
    counts: Counter[str] = Counter()
    for turn in labeled:
        speaker = normalize_speaker(turn.get("speaker")) or ""
        counts[speaker] += len(str(turn.get("text") or ""))
    if len(counts) <= max_parties:
        return transcript
    keep = [name for name, _ in counts.most_common(max_parties)]
    prospect = keep[-1]
    remapped: list[dict[str, str]] = []
    for turn in turns:
        speaker = normalize_speaker(turn.get("speaker"))
        text = str(turn.get("text") or "").strip()
        if not text:
            continue
        if speaker and speaker not in keep:
            speaker = prospect
        remapped.append({"speaker": speaker, "text": text})
    return serialize_transcript_turns(merge_consecutive_turns(remapped))


def raw_speaker_count(transcript: str) -> int:
    speakers = {
        normalize_speaker(t.get("speaker"))
        for t in parse_transcript_turns(transcript)
        if normalize_speaker(t.get("speaker"))
    }
    return len(speakers)


def canonicalize_rep_prospect_speakers(
    transcript: str,
    roles: Optional[dict[str, str]] = None,
) -> str:
    """On 2-party recordings, map the sales-rep voice to S1 and everyone else to S2.

    HubSpot phone audio often inverts Speechmatics IDs, so S2 gets the pitch
    ('soy Danny, fundador… te llamo Íñigo') while the UI still labels S2 as the contact.
    """
    turns = parse_transcript_turns(transcript)
    labeled = [t for t in turns if normalize_speaker(t.get("speaker"))]
    if len(labeled) < 2:
        return transcript

    roles = roles or {}
    scores: dict[str, int] = defaultdict(int)
    for turn in labeled:
        speaker = normalize_speaker(turn.get("speaker")) or "S?"
        scores[speaker] += _rep_turn_score(str(turn.get("text") or ""), roles)

    if not scores:
        return transcript
    rep_id, best = max(scores.items(), key=lambda item: (item[1], item[0] == "S1"))
    if best < 2:
        return transcript

    remapped: list[dict[str, str]] = []
    for turn in turns:
        speaker = normalize_speaker(turn.get("speaker"))
        text = str(turn.get("text") or "").strip()
        if not text:
            continue
        new_speaker = "S1" if speaker == rep_id else ("S2" if speaker else None)
        remapped.append({"speaker": new_speaker, "text": text})
    return serialize_transcript_turns(merge_consecutive_turns(remapped))


def _fold_key(value: str) -> str:
    nfd = unicodedata.normalize("NFD", value or "")
    return "".join(c for c in nfd if unicodedata.category(c) != "Mn").lower()


# Spoken letter names by language. V is never B ("be"/"bee"/"bê").
_LETTER_NAMES: dict[str, dict[str, str]] = {
    "es": {
        "a": "a",
        "be": "b",
        "ce": "c",
        "de": "d",
        "e": "e",
        "efe": "f",
        "ge": "g",
        "hache": "h",
        "i": "i",
        "jota": "j",
        "ka": "k",
        "ele": "l",
        "eme": "m",
        "ene": "n",
        "o": "o",
        "pe": "p",
        "cu": "q",
        "erre": "r",
        "ese": "s",
        "te": "t",
        "u": "u",
        "uve": "v",
        "doble uve": "w",
        "uve doble": "w",
        "doble u": "w",
        "equis": "x",
        "i griega": "y",
        "ye": "y",
        "zeta": "z",
        "enie": "ñ",
    },
    "en": {
        "ay": "a",
        "bee": "b",
        "cee": "c",
        "dee": "d",
        "ee": "e",
        "ef": "f",
        "gee": "g",
        "aitch": "h",
        "eye": "i",
        "jay": "j",
        "kay": "k",
        "el": "l",
        "em": "m",
        "en": "n",
        "oh": "o",
        "pee": "p",
        "cue": "q",
        "ar": "r",
        "ess": "s",
        "tee": "t",
        "you": "u",
        "vee": "v",
        "double u": "w",
        "ex": "x",
        "why": "y",
        "zee": "z",
        "zed": "z",
    },
    "pt": {
        "a": "a",
        "be": "b",
        "ce": "c",
        "de": "d",
        "e": "e",
        "efe": "f",
        "ge": "g",
        "aga": "h",
        "i": "i",
        "jota": "j",
        "ka": "k",
        "ele": "l",
        "eme": "m",
        "ene": "n",
        "o": "o",
        "pe": "p",
        "que": "q",
        "erre": "r",
        "esse": "s",
        "te": "t",
        "u": "u",
        "ve": "v",
        "dablio": "w",
        "xis": "x",
        "ipsilon": "y",
        "ze": "z",
    },
    "fr": {
        "a": "a",
        "be": "b",
        "ce": "c",
        "de": "d",
        "e": "e",
        "effe": "f",
        "ge": "g",
        "ache": "h",
        "i": "i",
        "ji": "j",
        "ka": "k",
        "elle": "l",
        "emme": "m",
        "enne": "n",
        "o": "o",
        "pe": "p",
        "ku": "q",
        "erre": "r",
        "esse": "s",
        "te": "t",
        "u": "u",
        "ve": "v",
        "double ve": "w",
        "ixe": "x",
        "i grec": "y",
        "zede": "z",
    },
}
_LETTER_NAMES["ca"] = dict(_LETTER_NAMES["es"])
_AT_WORDS = {
    "es": frozenset({"arroba"}),
    "ca": frozenset({"arroba", "arrova"}),
    "en": frozenset({"at"}),
    "pt": frozenset({"arroba"}),
    "fr": frozenset({"arobase", "arobas"}),
}
_DOT_WORDS = {
    "es": frozenset({"punto"}),
    "ca": frozenset({"punt", "punto"}),
    "en": frozenset({"dot"}),
    "pt": frozenset({"ponto"}),
    "fr": frozenset({"point"}),
}


def _email_lang(spoken_language: Optional[str]) -> str:
    lang = (spoken_language or "es").strip().lower().split("-")[0]
    if lang in _LETTER_NAMES:
        return lang
    return "es"


def spelled_email_guidelines(spoken_language: Optional[str]) -> str:
    """How to reconstruct letter-by-letter emails for the spoken language."""
    lang = _email_lang(spoken_language)
    if lang == "en":
        return """
Spelled emails: write the address (do not leave it as letter names).
English letter names only — V is "vee", never "bee". B is "bee".
"at" = @, "dot" = ".".
"D A N I AT GMAIL DOT COM" → dani@gmail.com
"JAY AY VEE EYE E AR DOT VEE AY EL EL E AT GMAIL DOT COM" → javier.valle@gmail.com
Do not invent an address that was not spelled or spoken.
"""
    if lang == "pt":
        return """
Emails soletrados: escreve o endereço (não deixes as letras faladas).
V é "vê", nunca "bê". B é "bê". "arroba" = @, "ponto" = ".".
"DÊ A ENE I ARROBA GMAIL PONTO COM" → dani@gmail.com
Não inventes um email que não foi soletrado.
"""
    if lang == "fr":
        return """
Emails épétés: écris l'adresse (pas les noms de lettres).
V = "vé", jamais "bé". B = "bé". "arobase" = @, "point" = ".".
"DÉ A ENNE I AROBASE GMAIL POINT COM" → dani@gmail.com
N'invente pas une adresse qui n'a pas été épelée.
"""
    return """
Spelled emails: reconstruct the written address in the turn (do not leave letter names).
Spanish letter names only — never NATO, never English letter names.
V is "uve", NEVER "be". B is "be".
"arroba" = @, "punto" = ".".
"DE, A, ENE, I, ARROBA GMAIL PUNTO COM" → dani@gmail.com
"JOTA, A, UVE, I, E, ERRE, PUNTO, UVE, A, ELE, ELE, E, ARROBA GMAIL PUNTO COM" → javier.valle@gmail.com
"efe Gallardo arroba Ascale punto es" → fgallardo@ascale.es
Do not invent an address that was not spelled or spoken.
"""


def _email_tables(lang: str) -> tuple[dict[str, str], frozenset[str], frozenset[str]]:
    letters = {_fold_key(k): v for k, v in _LETTER_NAMES[lang].items()}
    at_words = _AT_WORDS.get(lang) or _AT_WORDS["es"]
    dot_words = _DOT_WORDS.get(lang) or _DOT_WORDS["es"]
    return letters, at_words, dot_words


_TOKEN_RE = re.compile(r"SPEAKER:|S\d+\b|[A-Za-zÁÉÍÓÚÜÑáéíóúüñ]+|@|\.", re.IGNORECASE)


def reconstruct_spelled_emails(
    transcript: str,
    spoken_language: Optional[str] = None,
) -> str:
    """Turn spoken letter-by-letter emails into written addresses. Language-specific."""
    if not transcript or not str(transcript).strip():
        return transcript
    lang = _email_lang(spoken_language)
    letters, at_words, dot_words = _email_tables(lang)
    tokens = list(_TOKEN_RE.finditer(transcript))
    if not tokens:
        return transcript

    def kind_value(raw: str) -> tuple[str, str]:
        folded = _fold_key(raw)
        if raw == "@" or folded in at_words:
            return "at", "@"
        if folded in dot_words:
            return "dot", "."
        if raw == ".":
            return "punct", "."
        if folded in {"speaker"} or folded.startswith("speaker") or re.fullmatch(r"s\d+", folded):
            return "skip", raw
        if folded in letters:
            return "letter", letters[folded]
        if len(folded) == 1 and folded.isalpha():
            return "letter", folded
        return "word", folded

    parsed: list[tuple[int, int, str, str]] = []
    for match in tokens:
        kind, value = kind_value(match.group())
        parsed.append((match.start(), match.end(), kind, value))

    filler = _STOP | {"ok", "okay", "vale", "bueno", "mira", "pues", "yeah", "yes"}
    replacements: list[tuple[int, int, str]] = []
    used: set[int] = set()
    for i, (_, _, kind, _) in enumerate(parsed):
        if kind != "at" or i in used:
            continue
        left: list[str] = []
        start_i = i
        j = i - 1
        while j >= 0 and (i - j) <= 28:
            _s, _e, k, v = parsed[j]
            if k == "skip" or (k == "word" and v in filler) or k == "punct":
                j -= 1
                continue
            if k in {"letter", "dot"}:
                left.append(v)
                start_i = j
                j -= 1
                continue
            if k == "word" and v and v.isalpha() and len(v) >= 3 and not left:
                k2 = j - 1
                while k2 >= 0 and parsed[k2][2] in {"skip", "punct"}:
                    k2 -= 1
                if k2 >= 0 and parsed[k2][2] == "letter" and len(parsed[k2][3]) == 1:
                    left.append(v)
                    start_i = j
                    left.append(parsed[k2][3])
                    start_i = k2
                break
            break
        left.reverse()
        right: list[str] = []
        end_i = i
        j = i + 1
        while j < len(parsed) and (j - i) <= 16:
            _s, _e, k, v = parsed[j]
            if k == "skip" or k == "punct":
                if k == "punct":
                    right.append(".")
                    end_i = j
                j += 1
                continue
            if k in {"letter", "dot", "word"}:
                already = "".join(right).strip(".")
                if already and re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,8}", already) and k == "word" and len(v) > 3:
                    break
                right.append(v)
                end_i = j
                j += 1
                continue
            break
        local = "".join(left).strip(".")
        domain = "".join(right).strip(".")
        if len(local) < 2 or "." not in domain or "@" in local:
            continue
        if not re.fullmatch(r"[a-z0-9._%+-]+", local):
            continue
        if not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,8}", domain):
            continue
        email = f"{local}@{domain}"
        replacements.append((parsed[start_i][0], parsed[end_i][1], email))
        used.update(range(start_i, end_i + 1))

    if not replacements:
        return transcript
    out = transcript
    for start, end, email in reversed(replacements):
        out = out[:start] + email + out[end:]
    return out


def prepare_transcript_for_extraction(
    transcript: str,
    glossary: Optional[list[dict[str, Any]]] = None,
    existing_values: Optional[dict[str, Any]] = None,
    extra_names: Optional[list[str]] = None,
    spoken_language: Optional[str] = None,
    two_party: bool = False,
    speakers_verified: bool = False,
) -> tuple[str, str]:
    """Deterministic aliases, casing, S1/S2 remap, spelled emails. No LLM — safe before extract."""
    transcript = normalize_diarized_transcript(transcript)
    terms = collect_sanitize_terms(glossary, existing_values, extra_names)
    cleaned = sanitize_transcript(transcript, terms)
    if cleaned.replacements:
        logger.info(
            "Transcript sanitizer applied %d replacement(s): %s",
            len(cleaned.replacements),
            cleaned.replacements[:8],
        )
    roles = role_hints_from_context(existing_values, extra_names)
    text = cleaned.text
    if speakers_verified:
        text = keep_verified_speakers(transcript, text)
    else:
        if two_party:
            text = collapse_extra_speakers(text)
        text = canonicalize_rep_prospect_speakers(text, roles)
    if not spoken_language:
        try:
            from app.services.session_entities import get_batch_stt_language

            spoken_language = get_batch_stt_language()
        except Exception:
            spoken_language = None
    text = reconstruct_spelled_emails(text, spoken_language=spoken_language)
    return text, format_terms_for_llm(terms)


def start_transcript_patch(
    transcript: str,
    glossary: Optional[list[dict[str, Any]]],
    existing_values: Optional[dict[str, Any]],
    extra_names: Optional[list[str]],
    *,
    two_party: bool = False,
    spoken_language: Optional[str] = None,
) -> Optional["asyncio.Task"]:
    """Start the LLM repair of misheard words (transcript_patch.py) and return at once, so it can
    run while the call is read and extracted. Two-channel desktop calls are repaired too: live
    transcripts mishear brands ("PayDrive"), and a patch only replaces words inside a turn, so
    the speakers the channels gave stay exactly as they were."""
    from app.services.transcript_patch import patch_transcript

    if not spoken_language:
        try:
            from app.services.session_entities import get_batch_stt_language

            spoken_language = get_batch_stt_language()
        except Exception:
            spoken_language = None
    terms = collect_sanitize_terms(glossary, existing_values, extra_names)
    roles = role_hints_from_context(existing_values, extra_names)

    async def run() -> tuple[Any, float]:
        started = time.perf_counter()
        result = await patch_transcript(transcript, terms, roles, spoken_language=spoken_language, two_party=two_party)
        return result, time.perf_counter() - started

    return asyncio.ensure_future(run())


async def finish_transcript_patch(task: Optional["asyncio.Task"], *, rules_ms: Optional[int] = None) -> Optional[Any]:
    """Wait for the repair (normally already done) and record the "sanitize" stage: how long the
    call itself took, how long extraction then waited for it (0 = fully hidden), and every edit
    it applied or refused. Never raises."""
    from app.services.pipeline_meta import record_stage

    if task is None:
        record_stage("sanitize", time.perf_counter(), skipped="not_started")
        return None
    waiting = time.perf_counter()
    try:
        result, took = await task
    except asyncio.CancelledError:
        current = asyncio.current_task()
        if task.cancelled() and not (current and current.cancelling()):
            record_stage("sanitize", time.perf_counter(), skipped="cancelled")
            return None
        raise  # this coroutine itself is being cancelled
    except Exception as exc:  # patch_transcript does not raise; a cancelled or broken task is not the memo's problem
        logger.warning("Transcript patch task failed: %s", exc)
        record_stage("sanitize", time.perf_counter(), skipped=f"error:{type(exc).__name__}")
        return None
    record_stage(
        "sanitize", time.perf_counter() - took,
        waited_ms=round((time.perf_counter() - waiting) * 1000), rules_ms=rules_ms, **result.stage_info(),
    )
    return result


def cancel_transcript_patch(task: Optional["asyncio.Task"]) -> None:
    if task is not None and not task.done():
        task.cancel()


async def prepare_transcript_for_extraction_async(
    transcript: str,
    glossary: Optional[list[dict[str, Any]]] = None,
    existing_values: Optional[dict[str, Any]] = None,
    extra_names: Optional[list[str]] = None,
    spoken_language: Optional[str] = None,
    two_party: bool = False,
    speakers_verified: bool = False,
) -> tuple[str, str]:
    """`prepare_transcript_for_extraction` plus the LLM patch, one after the other, for paths
    that have nothing to overlap it with (re-extract, WhatsApp). Same return value; the rule-
    cleaned text comes back whenever the patch does not apply."""
    started = time.perf_counter()
    text, glossary_text = prepare_transcript_for_extraction(
        transcript, glossary, existing_values, extra_names,
        spoken_language=spoken_language, two_party=two_party, speakers_verified=speakers_verified,
    )
    rules_ms = round((time.perf_counter() - started) * 1000)
    task = start_transcript_patch(
        text, glossary, existing_values, extra_names,
        two_party=two_party, spoken_language=spoken_language,
    )
    patched = await finish_transcript_patch(task, rules_ms=rules_ms)
    return (patched.text if patched else text), glossary_text


async def sanitize_user_transcript(
    transcript: str,
    user_id: str,
    supabase: Any,
    *,
    memo_data: Optional[dict[str, Any]] = None,
    existing_values: Optional[dict[str, Any]] = None,
    speakers_verified: bool = False,
) -> str:
    """Load glossary + CRM names, then cheap deterministic repair (no LLM)."""
    values = existing_values
    if values is None and memo_data is not None:
        try:
            from app.services.extraction_context import load_existing_crm_values

            values = await load_existing_crm_values(supabase, user_id, memo_data)
        except Exception:
            values = {}
    source = (memo_data or {}).get("source") or (memo_data or {}).get("source_type") or ""
    return sanitize_transcript_now(
        transcript, user_id, supabase, values=values, source=source, speakers_verified=speakers_verified
    )


def sanitize_transcript_now(
    transcript: str,
    user_id: str,
    supabase: Any,
    *,
    values: Optional[dict[str, Any]] = None,
    source: str = "",
    speakers_verified: bool = False,
) -> str:
    """sanitize_user_transcript once the CRM values are known: blocking reads (glossary, profile)
    and a CPU repair, so async code runs it with asyncio.to_thread."""
    from app.services.glossary import GlossaryService
    from app.services.session_entities import load_stt_profile

    glossary = GlossaryService(supabase).user_glossary(user_id)
    profile = load_stt_profile(supabase, user_id)
    # Positional (the salesperson, then their company), as collect_sanitize_terms and role_hints read it.
    extra = [profile.get("full_name"), profile.get("company_name")]
    langs = profile.get("stt_languages") or ["es"]
    spoken = langs[0] if langs else "es"
    cleaned, _ = prepare_transcript_for_extraction(
        transcript,
        glossary,
        values,
        extra_names=extra,
        spoken_language=spoken,
        two_party=is_two_party_source(source),
        speakers_verified=speakers_verified,
    )
    return cleaned
