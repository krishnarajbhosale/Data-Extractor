"""Split a bilingual part-name cell into its English and Russian halves.

The invoices stack both names in one cell, usually 'ENGLISH / Русский'. Splitting on '/'
is unsafe - the separator is inconsistent ('COMPL/ ролик', 'COMPLETE /Ролик',
'8"/ Ролик') and '/' also occurs inside English names. Splitting on script is
deterministic and needs no AI: find where the text changes alphabet.
"""

from __future__ import annotations

import re

from .normalize import collapse_whitespace, has_cyrillic, has_latin

_CYRILLIC_CHAR = re.compile(r"[Ѐ-ӿ]")
_LATIN_CHAR = re.compile(r"[A-Za-z]")

# Separator debris left behind at the boundary once the two halves are cut apart.
_EDGE_JUNK = " /\\-–—:;,.\t"


def split_bilingual(raw: str | None) -> tuple[str, str]:
    """Return (english, russian). Either may be '' if the cell had only one script.

    The split point is the first Cyrillic character, so everything before it is the
    English name and everything from it onward is the Russian name. Degree signs, quotes,
    digits and units stay attached to whichever side they sit on.
    """
    text = collapse_whitespace(raw)
    if not text:
        return "", ""

    if not has_cyrillic(text):
        return text, ""

    if not has_latin(text):
        return "", text.strip(_EDGE_JUNK)

    first_cyr = _CYRILLIC_CHAR.search(text)
    last_latin = None
    for m in _LATIN_CHAR.finditer(text):
        last_latin = m

    # Normal case: all Latin, then all Cyrillic.
    if last_latin and first_cyr and last_latin.start() < first_cyr.start():
        english = text[: first_cyr.start()]
        russian = text[first_cyr.start():]
        return english.strip(_EDGE_JUNK), russian.strip(_EDGE_JUNK)

    # Interleaved - e.g. a Russian name containing a Latin model token, or the two
    # languages in the reverse order. Fall back to grouping by script per word, which
    # keeps every token rather than dropping the minority script.
    return _split_by_word_script(text)


def _split_by_word_script(text: str) -> tuple[str, str]:
    """Assign each whitespace token to the script that dominates it."""
    english_words: list[str] = []
    russian_words: list[str] = []

    for word in text.split(" "):
        cyr = len(_CYRILLIC_CHAR.findall(word))
        lat = len(_LATIN_CHAR.findall(word))
        if cyr > lat:
            russian_words.append(word)
        elif lat > cyr:
            english_words.append(word)
        else:
            # No letters at all (digits, '8"', '10°'). Attach to whichever side is
            # currently open, preferring English so units stay with the English name.
            (english_words if english_words or not russian_words else russian_words).append(word)

    english = " ".join(english_words).strip(_EDGE_JUNK)
    russian = " ".join(russian_words).strip(_EDGE_JUNK)
    return english, russian
