"""Asset briefs to SDXS prompts. Tested on SDXS-512 (one step, no guidance): the framing words have to come first or
an object picture turns into a whole scene; "quality" words like "high detail, sharp focus" turn a texture into speckle
noise; colour and mood words mean nothing in a black-and-white heightmap; and CLIP stops reading after 75 word pieces,
so the least important details go last (the worker drops them from the end with the real tokenizer)."""
from __future__ import annotations

import re

# kind -> the framing that always leads the prompt
FRAMING = {
    "texture": "seamless tileable texture, top-down, flat even lighting",
    "sky": "panoramic sky, wide horizon, game skybox",
    "heightmap": "grayscale heightmap, top-down, smooth gradients, black is low, white is high",
    "object": "3d game asset, single object, plain white background, full view, three-quarter view, centred",
    "picture": "",
}
QUALITY_WORDS = ("high detail", "highly detailed", "ultra detailed", "very detailed", "detailed", "sharp focus",
                 "masterpiece", "best quality", "high quality", "4k", "8k", "16k", "uhd", "hd", "hdr",
                 "photorealistic", "hyperrealistic", "trending on artstation", "award winning")
COLOUR_WORDS = ("red", "orange", "yellow", "green", "blue", "purple", "violet", "pink", "brown", "golden", "gold",
                "silver", "teal", "turquoise", "colorful", "colourful", "vibrant", "cheerful", "bright", "sunny",
                "daytime", "night", "dusk", "dawn", "warm", "cool", "pastel", "lush", "moody", "gloomy", "happy",
                "stylized", "stylised", "hand-painted", "cartoon", "low-poly", "low poly", "realistic")
# filler the framing already says (Zubzero's real prompts repeated these)
FRAMING_ECHOES = ("seamless", "tileable", "seamless tileable", "texture", "top-down", "flat even lighting",
                  "even lighting", "no shadows", "game asset", "3d game asset", "single object", "centred", "centered",
                  "plain white background", "white background", "full view", "three-quarter view", "skybox",
                  "game skybox", "wide horizon", "panoramic sky", "panorama", "seamless wide panorama", "heightmap",
                  "grayscale heightmap", "smooth gradients", "black is low", "white is high", "no objects")


def _parts(text: str) -> list[str]:
    return [p.strip(" .;") for p in re.split(r"[,\n]", text or "") if p.strip(" .;")]


def _words_out(part: str, words: tuple[str, ...]) -> str:
    for w in sorted(words, key=len, reverse=True):
        part = re.sub(rf"(?<![\w-]){re.escape(w)}(?![\w-])", " ", part, flags=re.I)
    return re.sub(r"\s+", " ", part).strip()


def build(kind: str, subject: str, details: str = "", style: str = "") -> tuple[str, int]:
    """The prompt for one picture and how many leading comma-parts are framing (never dropped): framing, then the
    subject, its style, then the details in the order given (most important first)."""
    if kind not in FRAMING:
        raise ValueError(f"kind is one of {', '.join(FRAMING)}")
    framing = _parts(FRAMING[kind])
    seen = {p.lower() for p in framing}
    echoes = {e.lower() for e in FRAMING_ECHOES} if framing else set()
    out = []
    for part in _parts(subject) + _parts(style) + _parts(details):
        part = _words_out(part, QUALITY_WORDS)
        if kind == "heightmap":
            part = _words_out(part, COLOUR_WORDS)
        if framing:
            part = _words_out(part, tuple(e for e in FRAMING_ECHOES if " " in e or e in ("texture", "heightmap")))
        key = part.lower()
        if not part or key in seen or key in echoes:
            continue
        seen.add(key)
        out.append(part)
    if not out:
        raise ValueError("say what the picture should show")
    return ", ".join(framing + out), len(framing)
