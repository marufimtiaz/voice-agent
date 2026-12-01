"""Local agreement for live transcripts.

Turns successive Whisper hypotheses of one utterance into display text:
words two consecutive runs agree on are "settled" and never change again;
the rest of the newest hypothesis is the "tail", which may still change.
"""

import string

_EDGE_PUNCTUATION = string.punctuation + "‘’“”…–—"


def _normalise(word: str) -> str:
    return word.lower().strip(_EDGE_PUNCTUATION)


class LocalAgreement:
    def __init__(self) -> None:
        self._previous: list[str] = []
        self._committed: list[str] = []

    def reset(self) -> None:
        self._previous = []
        self._committed = []

    def update(self, hypothesis: str) -> tuple[str, str]:
        words = hypothesis.split()
        if not words:
            return " ".join(self._committed), ""

        agreed = 0
        for old, new in zip(self._previous, words):
            if _normalise(old) != _normalise(new):
                break
            agreed += 1

        # Extend only beyond what is already committed; keep committed spelling.
        for i in range(len(self._committed), agreed):
            self._committed.append(words[i])

        self._previous = words
        return " ".join(self._committed), " ".join(words[len(self._committed):])
