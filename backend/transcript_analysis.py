"""Deterministic local transcript feature extraction (no LLM).

Uses word-level timestamps from Faster-Whisper and sentence units from detect.build_units()
to extract:
- Speech density (words-per-second conversational optimum curve)
- Sentence boundary completeness & pause-before-start contrast
- Deterministic linguistic cues (questions, exclamations, numbers, EN/ID hook starters,
  and boilerplate/outro penalties)
- Optional transcript word confidence when exposed by the transcription engine.
"""
import re

from detect import build_units

_HOOK_CUES = re.compile(
    r"\b(why|how|what|secret|mistake|never|always|actually|truth|wait|stop|tip|tips|"
    r"kenapa|mengapa|bagaimana|rahasia|ternyata|jangan|kesalahan|fakta|cara|tips|tunggu)\b",
    re.I,
)
_BOILERPLATE = re.compile(
    r"\b(subscribe|like and share|link in description|sponsored by|terima kasih sudah menonton|"
    r"jangan lupa subscribe|follow akun|klik tombol like)\b",
    re.I,
)
_NUMBER_RE = re.compile(r"\b\d+(?:[.,]\d+)?%?\b")
_END_PUNCT_RE = re.compile(r"[.?!…]$")
_DANGLING_START_RE = re.compile(
    r"^(and|but|so|or|because|then|it|that|this|they|he|she|dan|tapi|tetapi|jadi|atau|karena|lalu|itu|ini|mereka)\b",
    re.I,
)
_CONCLUSION_RE = re.compile(
    r"\b(so the lesson|that is why|in short|the key is|the point is|bottom line|finally|therefore|"
    r"intinya|kesimpulannya|itulah kenapa|jadi kuncinya|akhirnya|pelajarannya)\b",
    re.I,
)
_CONTRAST_RE = re.compile(
    r"\b(however|instead|surprisingly|turns out|plot twist|the problem is|"
    r"namun|padahal|ternyata|masalahnya|faktanya)\b",
    re.I,
)


def analyze_transcript(words: list[dict], duration_s: float) -> dict:
    """Build reusable transcript structure and summary metadata."""
    clean_words = [
        w for w in (words or [])
        if isinstance(w, dict) and (w.get("t") or "").strip() and float(w.get("e", 0)) >= float(w.get("s", 0))
    ]
    if not clean_words:
        return {
            "available": False,
            "reason": "no_speech",
            "word_count": 0,
            "units": [],
            "words": [],
            "confidence_available": False,
            "avg_wps": 0.0,
        }

    units = build_units(clean_words)
    probs = [float(w["p"]) for w in clean_words if w.get("p") is not None]
    avg_wps = len(clean_words) / max(1.0, duration_s)
    return {
        "available": True,
        "reason": None,
        "word_count": len(clean_words),
        "units": units,
        "words": clean_words,
        "confidence_available": len(probs) > 0,
        "avg_wps": round(avg_wps, 3),
    }


def score_transcript_window(tr_data: dict, start_s: float, end_s: float) -> dict:
    """Score a candidate [start_s, end_s] window using deterministic transcript rules."""
    if not tr_data or not tr_data.get("available"):
        return {
            "available": False,
            "speech_density": None,
            "structure": None,
            "confidence": None,
            "hook_text": "",
            "word_count": 0,
            "cues": [],
        }

    dur = max(0.5, end_s - start_s)
    all_words = tr_data["words"]
    win_words = [w for w in all_words if w["e"] > start_s and w["s"] < end_s]
    if not win_words:
        return {
            "available": False,
            "speech_density": 0.0,
            "structure": 0.0,
            "confidence": None,
            "hook_text": "",
            "word_count": 0,
            "cues": [],
        }

    # 1. Speech density (optimal conversational pace ~1.8 - 3.6 words/sec)
    wps = len(win_words) / dur
    if wps < 0.4:
        density = wps / 0.4 * 0.25
    elif wps <= 1.8:
        density = 0.25 + ((wps - 0.4) / 1.4) * 0.75
    elif wps <= 3.6:
        density = 1.0
    else:
        density = max(0.45, 1.0 - (wps - 3.6) * 0.15)

    # 2. Structure & deterministic context-aware linguistic cues
    full_text = " ".join(w["t"] for w in win_words)
    opening_words = [w["t"] for w in win_words if w["s"] <= start_s + 6.0][:18]
    opening_text = " ".join(opening_words)
    closing_words = [w["t"] for w in win_words if w["e"] >= end_s - 6.0][-18:]
    closing_text = " ".join(closing_words)

    struct = 0.40
    opening_strength = 0.45
    ending_completeness = 0.45
    context_completeness = 0.55
    cues: list[str] = []
    penalties: list[str] = []

    # Clean ending punctuation
    if _END_PUNCT_RE.search(win_words[-1]["t"]):
        struct += 0.16
        ending_completeness += 0.30
        cues.append("clean sentence ending")
    else:
        ending_completeness -= 0.20
        penalties.append("mid-sentence ending")

    # Clean pause right before opening word
    first_idx = all_words.index(win_words[0])
    prev_gap = (win_words[0]["s"] - all_words[first_idx - 1]["e"]) if first_idx > 0 else 1.0
    if prev_gap >= 0.35:
        struct += 0.12
        opening_strength += 0.18
        context_completeness += 0.15
        cues.append("clean opening pause")

    # Dangling pronoun/conjunction start without clean pause suggests mid-thought cut
    if _DANGLING_START_RE.search(opening_text) and prev_gap < 0.45:
        struct -= 0.14
        opening_strength -= 0.22
        context_completeness -= 0.22
        penalties.append("dangling opening reference")

    # Question / exclamation / numbers / hook markers in opening
    if "?" in opening_text:
        struct += 0.14
        opening_strength += 0.20
        cues.append("opening question")
        # Q&A continuity: question in opening followed by substantive answer words
        if len(win_words) >= 18 and "?" not in closing_text:
            context_completeness += 0.18
            cues.append("Q&A exchange")
    if "!" in full_text:
        struct += 0.08
        cues.append("emphasis")
    if _NUMBER_RE.search(opening_text):
        struct += 0.08
        opening_strength += 0.10
        cues.append("concrete number")
    if _HOOK_CUES.search(opening_text):
        struct += 0.14
        opening_strength += 0.16
        cues.append("hook phrasing")
    if _CONTRAST_RE.search(full_text):
        context_completeness += 0.10
        cues.append("contrast/turn cue")
    if _CONCLUSION_RE.search(closing_text):
        ending_completeness += 0.22
        cues.append("conclusion phrasing")

    # Boilerplate / outro penalty
    if _BOILERPLATE.search(full_text):
        struct -= 0.35
        context_completeness -= 0.35
        cues.append("outro/boilerplate penalty")
        penalties.append("outro/boilerplate")

    struct = max(0.0, min(1.0, struct))
    opening_strength = max(0.0, min(1.0, opening_strength))
    ending_completeness = max(0.0, min(1.0, ending_completeness))
    context_completeness = max(0.0, min(1.0, context_completeness))

    # 3. Optional confidence
    probs = [float(w["p"]) for w in win_words if w.get("p") is not None]
    conf = round(sum(probs) / len(probs), 4) if probs else None

    # Deterministic human-readable title from opening words (up to 60 chars)
    hook_title = opening_text.strip()
    if len(hook_title) > 58:
        hook_title = hook_title[:55].rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"

    return {
        "available": True,
        "speech_density": round(density, 4),
        "structure": round(struct, 4),
        "opening_strength": round(opening_strength, 4),
        "ending_completeness": round(ending_completeness, 4),
        "context_completeness": round(context_completeness, 4),
        "confidence": conf,
        "hook_text": hook_title or "Local Clip",
        "word_count": len(win_words),
        "wps": round(wps, 2),
        "cues": cues,
        "penalties": penalties,
    }
