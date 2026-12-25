'''Compares what the user plays with what the song expects (Plan Part 3.5).

Pure: no audio, no clock, no threads. Times are song seconds, and tolerances are
passed in with every call because they're fixed in *real* time, so their length in
song time depends on the practice tempo.
'''
from __future__ import annotations

import bisect
from dataclasses import dataclass, field

# Real seconds a key press may be off and still count.
TOLERANCE_S = 0.15

# The same key at practically the same moment, in two tracks: one key press.
_SAME_NOTE_S = 0.02

PENDING, HIT, MISSED = 'pending', 'hit', 'missed'


@dataclass
class Target:
    start_s: float
    note: int
    state: str = PENDING
    error_s: float = 0.0   # song seconds; positive = late


@dataclass(frozen=True)
class Score:
    hits: int = 0
    missed: int = 0
    wrong: int = 0
    mean_error_s: float = 0.0   # real seconds, hits only; positive = late

    @property
    def percent(self) -> int | None:
        total = self.hits + self.missed + self.wrong
        return round(100 * self.hits / total) if total else None


@dataclass
class ScoredPass:
    '''One run through the expected notes, e.g. one repeat of a loop.'''
    wrong: int = 0
    _targets: list[Target] = field(default_factory=list)          # by time
    _by_key: dict[tuple[float, int], Target] = field(default_factory=dict)
    _by_note: dict[int, list[Target]] = field(default_factory=dict)
    _next: int = 0   # everything before this has been hit or missed
    _errors: list[float] = field(default_factory=list)   # real seconds

    @classmethod
    def of(cls, notes: list[tuple[float, int]], start: float, end: float) -> 'ScoredPass':
        '''`notes` is (start_s, note), sorted; those in [start, end) are expected.'''
        self = cls()
        first = bisect.bisect_left(notes, (start - 1e-6, -1))
        last = bisect.bisect_left(notes, (end - 1e-6, -1))
        for start_s, note in notes[first:last]:
            same = self._by_note.setdefault(note, [])
            if same and start_s - same[-1].start_s < _SAME_NOTE_S:
                target = same[-1]
            else:
                target = Target(start_s, note)
                same.append(target)
                self._targets.append(target)
            self._by_key[start_s, note] = target
        return self

    def press(self, at: float, note: int, scale: float = 1.0) -> bool:
        '''Try to match a key press to the nearest unplayed instance of that note.
        A press that matches nothing is not counted: that's up to the caller, who
        may have another pass to try (see count_wrong).
        '''
        tolerance = TOLERANCE_S * scale
        candidates = self._by_note.get(note, [])
        i = bisect.bisect_left(candidates, at - tolerance, key=lambda t: t.start_s)
        best = None
        for target in candidates[i:]:
            if target.start_s > at + tolerance:
                break
            if target.state == PENDING and (
                    best is None or abs(target.start_s - at) < abs(best.start_s - at)):
                best = target
        if best is None:
            return False
        best.state, best.error_s = HIT, at - best.start_s
        self._errors.append(best.error_s / scale)
        return True

    def count_wrong(self) -> None:
        self.wrong += 1

    def expire(self, now: float, scale: float = 1.0) -> None:
        '''Mark as missed whatever can no longer be hit.'''
        limit = now - TOLERANCE_S * scale
        while self._next < len(self._targets) and self._targets[self._next].start_s < limit:
            if self._targets[self._next].state == PENDING:
                self._targets[self._next].state = MISSED
            self._next += 1

    def state(self, start_s: float, note: int) -> str | None:
        '''None for a note that isn't expected.'''
        target = self._by_key.get((start_s, note))
        return target.state if target else None

    @property
    def score(self) -> Score:
        hits = len(self._errors)
        return Score(
            hits, sum(t.state == MISSED for t in self._targets), self.wrong,
            sum(self._errors) / hits if hits else 0.0)
