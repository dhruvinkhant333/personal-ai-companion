"""Fast pure-Python Devanagari to Roman Hinglish transliterator."""

from __future__ import annotations

import re

_DEVA_RE = re.compile(r"[\u0900-\u097F]")
_RUN_RE = re.compile(r"[\u0900-\u097F]+")
_XM_PRE_RE = re.compile(r"\b(ai|ml|ds|dbms|os|cs|mera|meri|my|next|kal|math|physics|mock)\s+xm\b", re.IGNORECASE)
_XM_POST_RE = re.compile(r"\bxm\s+(hai|ko|ka|ke|next|kal|on|is|mein|ki)\b", re.IGNORECASE)

_VOWELS = {
    "अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo",
    "ऋ": "ri", "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au", "ऑ": "o", "ऍ": "e",
}
_MATRAS = {
    "ा": "a", "ि": "i", "ी": "i", "ु": "u", "ू": "oo",
    "ृ": "ri", "े": "e", "ै": "ai", "ो": "o", "ौ": "au", "ॉ": "o", "ॅ": "e",
}
_CONS = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "ng",
    "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "ny",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n",
    "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m",
    "य": "y", "र": "r", "ल": "l", "ळ": "l", "व": "v",
    "श": "sh", "ष": "sh", "स": "s", "ह": "h",
    "क़": "q", "ख़": "kh", "ग़": "gh", "ज़": "z", "ड़": "d", "ढ़": "dh", "फ़": "f", "य़": "y",
}
_NUKTA_MAP = {"क": "q", "ख": "kh", "ग": "gh", "ज": "z", "ड": "d", "ढ": "dh", "फ": "f", "य": "y"}
_SIGNS = {"ं": "n", "ँ": "n", "ः": "h", "।": ".", "॥": "."}


def _translit_word(word: str) -> str:
    # List of [base_str, has_vowel, is_inherent_schwa]
    syls: list[list[object]] = []
    i, n = 0, len(word)
    while i < n:
        ch = word[i]
        if ch in _CONS:
            rom = _CONS[ch]
            i += 1
            if i < n and word[i] == "\u093c":  # nukta
                rom = _NUKTA_MAP.get(ch, rom)
                i += 1
            if i < n and word[i] == "\u094d":  # virama/halant
                syls.append([rom, False, False]); i += 1
            elif i < n and word[i] in _MATRAS:
                syls.append([rom + _MATRAS[word[i]], True, False]); i += 1
            else:
                syls.append([rom, True, True])
        elif ch in _VOWELS:
            syls.append([_VOWELS[ch], True, False]); i += 1
        elif ch in _SIGNS:
            syls.append([_SIGNS[ch], False, False]); i += 1
        elif ch in _MATRAS:
            syls.append([_MATRAS[ch], True, False]); i += 1
        else:
            i += 1
    if len(syls) > 1 and syls[-1][2]:
        syls[-1][1] = False; syls[-1][2] = False
    for idx in range(len(syls) - 2, 0, -1):
        if syls[idx][2] and syls[idx - 1][1] and syls[idx + 1][1]:
            syls[idx][1] = False; syls[idx][2] = False
    return "".join(str(s[0]) + ("a" if s[2] else "") for s in syls)


def devanagari_to_roman(text: str) -> str:
    """Convert Devanagari runs to everyday Roman Hinglish; leave Latin text untouched."""
    if not text or not _DEVA_RE.search(text):
        return text
    out = _RUN_RE.sub(lambda m: _translit_word(m.group(0)), text)
    out = _XM_PRE_RE.sub(r"\1 exam", out)
    return _XM_POST_RE.sub(r"exam \1", out)
