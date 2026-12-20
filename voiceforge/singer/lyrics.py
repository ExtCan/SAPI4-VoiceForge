"""The plugin's lyrics: the stream of syllables that the notes take one by one.

The text follows the Sing page's rules (:mod:`voiceforge.sing.lyrics`): words are separated by spaces, a
hyphen only splits a word for display (``twin-kle``), ``_`` (or ``~``) holds the previous syllable over the
next note and ``%`` leaves the next note silent.

When the notes outnumber the syllables, ``run_out`` decides: ``'repeat'`` starts the words again (a looping
pattern keeps singing), ``'vowel'`` sings "ah" and ``'silent'`` sings nothing.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import List, Optional, Tuple

from ..errors import VoiceForgeError

log = logging.getLogger('voiceforge.singer.lyrics')

__all__ = ['Lyrics', 'Item', 'RUN_OUT']

#: what the notes sing when the words run out
RUN_OUT = ('repeat', 'vowel', 'silent')


@dataclass(frozen=True)
class Item:
    """What one note sings: ``kind`` 'syl' (a syllable: its ``phones``, display ``label``, the ``word`` on a
    word's first syllable and the ``word_index``), 'melisma' (hold the previous syllable), 'skip' (silence) or
    'vowel' (the default vowel, no words)."""
    kind: str
    phones: Tuple[str, ...] = ()
    label: str = ''
    word: Optional[str] = None
    word_index: int = -1

    def key(self) -> Tuple:
        return (self.kind, self.phones, self.label, self.word, self.word_index)


_VOWEL = Item('vowel')
_SKIP = Item('skip')


class Lyrics:
    """The syllable stream of a lyric text. ``item(k)`` is what the k-th note of the song sings."""

    def __init__(self, text: str = '', run_out: str = 'repeat', phones_source: str = 'auto'):
        if run_out not in RUN_OUT:
            raise ValueError('run_out must be one of %s' % ', '.join(RUN_OUT))
        self.text = str(text or '')
        self.run_out = run_out
        self.items: List[Item] = []
        self.n_words = 0
        self.problem = ''
        if self.text.strip():
            try:
                self._parse(phones_source)
            except VoiceForgeError as e:
                self.problem = str(e)
                log.warning('lyrics: %s', e)

    def _parse(self, phones_source: str) -> None:
        from ..sing.lyrics import lyric_words
        words = lyric_words(self.text, phones_source)
        wi = -1
        for w in words:
            if w.mark == 'melisma':
                self.items.append(Item('melisma'))
                continue
            if w.mark == 'skip':
                self.items.append(_SKIP)
                continue
            if not w.syllables:
                continue
            wi += 1
            for si, s in enumerate(w.syllables):
                label = w.labels[si] if si < len(w.labels) else ''
                self.items.append(Item('syl', tuple(s.phones), label or ' '.join(s.phones),
                                       w.text if si == 0 else None, wi))
        self.n_words = wi + 1

    @property
    def syllables(self) -> int:
        """How many syllables the words have."""
        return sum(1 for it in self.items if it.kind == 'syl')

    def item(self, k: int) -> Item:
        """What note number ``k`` (0 = the song's first) sings."""
        if k < 0:
            k = 0
        n = len(self.items)
        if n == 0:
            return _VOWEL
        if k < n:
            return self.items[k]
        if self.run_out == 'vowel':
            return _VOWEL
        if self.run_out == 'silent':
            return _SKIP
        cycle, i = divmod(k, n)
        it = self.items[i]
        if it.kind != 'syl':
            return it
        # the same words again: other word numbers, so the repeat is not joined to the end of the last round
        return Item('syl', it.phones, it.label, it.word, it.word_index + cycle * max(1, self.n_words))
