"""Shared text helpers for entity keys, BM25, and embedding fields."""

from __future__ import annotations

import re
from typing import List, Optional, Set

from em_graph.build.entity_keys import normalize_entity_key
from em_graph.build.models import MemoryNode

_HAN_RE = re.compile(
    r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
    r"\U00020000-\U0002fa1f\U00030000-\U0003347f]+"
)
_TOKEN_RE = re.compile(rf"[a-z0-9]+|(?P<han>{_HAN_RE.pattern})", re.I)
MEMORY_SEARCH_TEXT_VERSION = "speaker_normalized_caption_v2_exact"

_FALLBACK_STOPWORDS = {
    "a",
    "an",
    "and",
    "are",
    "be",
    "do",
    "for",
    "from",
    "how",
    "i",
    "in",
    "is",
    "it",
    "me",
    "my",
    "of",
    "on",
    "or",
    "the",
    "to",
    "was",
    "what",
    "were",
    "with",
    "you",
    "your",
    "did",
    "does",
    "when",
    "where",
    "who",
    "why",
}

_NLTK_STOPWORDS: Optional[Set[str]] = None
_STEMMER = None


def memory_search_text(memory: MemoryNode) -> str:
    speaker = str(memory.speaker or "").strip()
    text_normalized = str(memory.text_normalized or "").strip()
    blip_caption = str(memory.blip_caption or "").strip()
    line = f'{speaker} said, "{text_normalized}"'
    if blip_caption:
        line += f" and shared {blip_caption}"
    return line.strip()


def _stopwords() -> Set[str]:
    global _NLTK_STOPWORDS
    if _NLTK_STOPWORDS is not None:
        return _NLTK_STOPWORDS
    try:
        from nltk.corpus import stopwords

        try:
            words = stopwords.words("english")
        except LookupError:
            import nltk

            nltk.download("stopwords", quiet=True)
            words = stopwords.words("english")
        _NLTK_STOPWORDS = {w.lower() for w in words}
    except Exception:
        _NLTK_STOPWORDS = set(_FALLBACK_STOPWORDS)
    return _NLTK_STOPWORDS


def _stemmer():
    global _STEMMER
    if _STEMMER is not None:
        return _STEMMER
    try:
        from nltk.stem import PorterStemmer

        _STEMMER = PorterStemmer()
    except Exception:
        _STEMMER = False
    return _STEMMER


def contains_han(text: str) -> bool:
    return _HAN_RE.search(text) is not None


def _han_tokens(span: str) -> List[str]:
    import jieba

    # Each two-character word is already counted once at its bigram offset.
    # Keep repeated occurrences, including pairs that cross word boundaries.
    words = [word for word in jieba.cut(span, HMM=False) if len(word) != 2]
    words.extend(span[i : i + 2] for i in range(len(span) - 1))
    return words


def tokenize_for_bm25(text: str) -> List[str]:
    """English Porter stems and Han words/bigrams, retaining term frequency."""
    out: List[str] = []
    for match in _TOKEN_RE.finditer(str(text or "").lower()):
        tok = match.group()
        if match.lastgroup == "han":
            out.extend(_han_tokens(tok))
            continue
        if len(tok) <= 1 or tok in _stopwords():
            continue
        stemmer = _stemmer()
        if stemmer and stemmer is not False:
            try:
                tok = stemmer.stem(tok)
            except Exception:
                pass
        out.append(tok)
    return out
