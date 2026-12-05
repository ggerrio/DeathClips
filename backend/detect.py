"""Local transcript unit and duration helpers (cloud LLM detection removed in Phase 1).

Deterministic local signal analysis and candidate scoring will be built on top of
these boundary helpers in Phase 2.
"""
import re

DURATIONS = {
    "30": (20, 40),
    "60": (45, 75),
    "90": (70, 105),
    "30-60": (25, 65),
    "60-90": (55, 95),
}


def build_units(words: list[dict]) -> list[dict]:
    """Group word tokens into natural utterance/sentence units.

    Splits on sentence-ending punctuation, pauses > 0.8s, or 30 words.
    """
    units, cur = [], []
    for i, w in enumerate(words):
        cur.append(i)
        nxt = words[i + 1] if i + 1 < len(words) else None
        end_punct = re.search(r"[.?!…]$", w["t"])
        gap = (nxt["s"] - w["e"]) if nxt else 99
        if end_punct or gap > 0.8 or len(cur) >= 30 or nxt is None:
            units.append({
                "w0": cur[0],
                "w1": cur[-1],
                "s": words[cur[0]]["s"],
                "e": words[cur[-1]]["e"],
                "text": " ".join(words[j]["t"] for j in cur),
            })
            cur = []
    return units


def fmt_time(s: float) -> str:
    return f"{int(s // 60)}:{int(s % 60):02d}"


def fit_duration(units: list[dict], a: int, b: int, lo: float, hi: float, total_dur: float):
    """Clamp/expand unit index range [a..b] to fit within [lo..hi] seconds at sentence boundaries."""
    a, b = max(0, min(a, len(units) - 1)), max(0, min(b, len(units) - 1))
    if b < a:
        a, b = b, a
    while b > a and units[b]["e"] - units[a]["s"] > hi:
        b -= 1
    while units[b]["e"] - units[a]["s"] < lo and b + 1 < len(units) and units[b + 1]["e"] - units[a]["s"] <= hi:
        b += 1
    start = max(0.0, units[a]["s"] - 0.15)
    end = min(total_dur, units[b]["e"] + 0.35)
    return a, b, start, end
