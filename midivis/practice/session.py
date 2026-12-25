'''Practice-mode state (Plan Part 3.5): what is being practised and how, and the
running score. App owns the engine and applies these choices to it; this module
never touches audio.

Timing: everything here is in *heard* song time (AudioEngine.get_heard_seconds).
People play along with what they hear, which trails the engine's clock by the
output latency; judged against the clock itself, good timing would score as late.

While a loop repeats, positions jump back. A press just before the jump may be an
early attempt at the loop's first note, and one just after it a late attempt at the
last, so the neighbouring passes are tried as well.
'''
from __future__ import annotations

import bisect
from collections import deque
from collections.abc import Callable

from midivis.midi.channel_remap import DRUM_CHANNEL
from midivis.midi.model import Timeline
from midivis.practice.hands import LEFT, RIGHT, assign_hands
from midivis.practice.scoring import TOLERANCE_S, Score, ScoredPass

HANDS = ('both', RIGHT, LEFT)
# What the app plays: everything, everything but the user's part, or only that.
PLAYBACK = ('all', 'others', 'mine')
TEMPO_MIN, TEMPO_MAX, TEMPO_STEP = 25, 150, 5   # percent

# Shorter than this and a loop is a buzz, whose repeats can't be told apart.
_MIN_LOOP_S = 0.25


class PracticeSession:
    def __init__(self) -> None:
        self.enabled = False
        # Settings. Change them through App.change_practice().
        self.tempo_percent = 100
        self.hand = 'both'
        self.track: int | None = None   # None = every track that isn't switched off
        self.playback = 'all'
        self.count_in = True
        self.looping = False
        self.loop_first = 0   # measures, 0-based, inclusive
        self.loop_last = 0
        # Settings file only: subtracted from every key press, for keyboards or
        # headphones with a delay the system doesn't report.
        self.timing_offset_ms = 0

        # The song. notes: (start_s, end_s, note, track_id, hand), sorted, no drums.
        self.notes: list[tuple[float, float, int, int, str]] = []
        self.tracks: dict[int, str] = {}
        self._measures: list[float] = [0.0, 0.0]   # start of each, and the last one's end
        self._hand_of: Callable[[int, int], str] = assign_hands({})
        self._enabled_tracks: set[int] = set()

        # Scoring.
        self._expected: list[tuple[float, int]] = []
        self._loop: tuple[float, float] | None = None   # as of begin()
        self._judge_from = 0.0   # presses before this aren't mistakes, just early
        self._pass: ScoredPass | None = None
        self._previous: ScoredPass | None = None   # until late presses are ruled out
        self._upcoming: ScoredPass | None = None
        self._last_position: float | None = None
        self.pass_number = 1
        self.last_score: Score | None = None   # of the previous repeat
        # (position, note), added by MIDI threads and taken by update().
        self._presses: deque[tuple[float, int]] = deque()
        self.feedback: dict[int, bool] = {}   # {key: was its latest press right?}

    # ── Settings ─────────────────────────────────────────────────────────

    def load_settings(self, cfg: dict) -> None:
        self.tempo_percent = max(TEMPO_MIN, min(TEMPO_MAX, int(cfg.get('tempo_percent', 100))))
        self.hand = cfg.get('hand') if cfg.get('hand') in HANDS else 'both'
        self.playback = cfg.get('playback') if cfg.get('playback') in PLAYBACK else 'all'
        self.count_in = bool(cfg.get('count_in', True))
        self.timing_offset_ms = cfg.get('timing_offset_ms', 0)

    def save_settings(self, cfg: dict) -> None:
        cfg.update(tempo_percent=self.tempo_percent, hand=self.hand, playback=self.playback,
                   count_in=self.count_in, timing_offset_ms=self.timing_offset_ms)

    def configure(self, **changes) -> None:
        '''Set the given settings, clamped to what's valid.'''
        for name, value in changes.items():
            setattr(self, name, value)
        self.tempo_percent = max(TEMPO_MIN, min(TEMPO_MAX, self.tempo_percent))
        last = self.n_measures - 1
        self.loop_first = max(0, min(last, self.loop_first))
        self.loop_last = max(0, min(last, self.loop_last))
        if self.loop_first > self.loop_last:   # the end that was moved pushes the other
            if 'loop_last' in changes and 'loop_first' not in changes:
                self.loop_first = self.loop_last
            else:
                self.loop_last = self.loop_first
        self._update_expected()

    # ── The song ─────────────────────────────────────────────────────────

    def set_song(self, timeline: Timeline, tracks: dict[int, str],
                 measure_times: list[tuple[int, float]], total_dur: float,
                 same_song: bool = False) -> None:
        '''`same_song`: it's been reloaded, so keep the loop and the chosen track.'''
        seconds = timeline.tempo_map.ticks_to_seconds
        self._hand_of = assign_hands(tracks)
        melodic = [ne for ne in timeline.note_events if ne.channel != DRUM_CHANNEL]
        self.notes = sorted(
            (seconds(ne.start_tick), seconds(ne.end_tick), ne.note, ne.track_id,
             self._hand_of(ne.track_id, ne.note)) for ne in melodic)
        used = {ne.track_id for ne in melodic}
        self.tracks = {tid: name for tid, name in tracks.items() if tid in used}
        self._enabled_tracks = set(tracks)
        starts = [t for _, t in measure_times]
        n = max(1, bisect.bisect_left(starts, total_dur - 0.001))
        self._measures = starts[:n + 1]
        if not same_song:
            self.looping = False
            self.loop_first = self.loop_last = 0
        if not same_song or self.track not in self.tracks:
            self.track = None
        self._pass = None
        self.configure()

    def set_enabled_tracks(self, enabled: set[int]) -> None:
        self._enabled_tracks = set(enabled)
        self._update_expected()

    @property
    def n_measures(self) -> int:
        return max(1, len(self._measures) - 1)

    def measure_at(self, seconds: float) -> int:
        return max(0, min(self.n_measures - 1,
                          bisect.bisect_right(self._measures, seconds + 0.001) - 1))

    @property
    def loop_seconds(self) -> tuple[float, float] | None:
        '''The section to repeat, if looping.'''
        if not (self.enabled and self.looping):
            return None
        start, end = self._measures[self.loop_first], self._measures[self.loop_last + 1]
        return (start, end) if end - start >= _MIN_LOOP_S else None

    def is_mine(self, track_id: int, hand: str) -> bool:
        '''Whether notes of this track and hand are the user's to play.'''
        if self.hand != 'both' and hand != self.hand:
            return False
        return track_id == self.track if self.track is not None else track_id in self._enabled_tracks

    def audio_filter(self) -> tuple | None:
        '''Identifies which notes should_sound() leaves out; None if it's none.'''
        if not self.enabled or self.playback == 'all':
            return None
        tracks = frozenset(self._enabled_tracks) if self.track is None else self.track
        return (self.playback, self.hand, tracks)

    def should_sound(self, track_id: int, note: int, is_drum: bool) -> bool:
        if not self.enabled or self.playback == 'all':
            return True
        mine = not is_drum and self.is_mine(track_id, self._hand_of(track_id, note))
        return mine == (self.playback == 'mine')

    def _update_expected(self) -> None:
        self._expected = [(start, note) for start, _, note, tid, hand in self.notes
                          if self.is_mine(tid, hand)]

    # ── Scoring ──────────────────────────────────────────────────────────

    def begin(self, position: float) -> None:
        '''Start scoring afresh from `position`: after a seek or a change of what
        is being practised.
        '''
        self._pass = None
        if not self.enabled:
            return
        self._loop = self.loop_seconds
        self._pass = ScoredPass.of(
            self._expected, position, self._loop[1] if self._loop else float('inf'))
        self._previous = self._upcoming = self.last_score = None
        self.pass_number = 1
        self._presses.clear()
        self.feedback = {}
        self.resume(position)

    def resume(self, position: float) -> None:
        '''Playback is about to (re)start at `position`, perhaps after a count-in.'''
        self._judge_from = position
        self._last_position = None

    def press(self, position: float, note: int) -> None:
        '''A key went down while `position` was being heard. Any thread.'''
        self._presses.append((position, note))

    def update(self, position: float, scale: float) -> None:
        '''Once per frame during playback. `scale` is the actual tempo scale.'''
        if self._pass is None:
            self.begin(position)
        if self._loop and self._last_position is not None \
                and self._last_position - position > self._loop_length / 2:
            self._next_pass()
        self._last_position = position

        while self._presses:
            at, note = self._presses.popleft()
            self.feedback[note] = self._judge(
                at - self.timing_offset_ms / 1000 * scale, note, position, scale)
        self._pass.expire(position, scale)
        if self._previous and position > self._loop[0] + TOLERANCE_S * scale:
            self._close_previous()

    def finish(self, scale: float) -> None:
        '''The song ended: anything not played was missed.'''
        if self._pass is not None:
            self.update(self._last_position or 0.0, scale)
            self._pass.expire(float('inf'))

    @property
    def score(self) -> Score:
        return self._pass.score if self._pass else Score()

    def note_state(self, start_s: float, note: int) -> str | None:
        ''''pending'/'hit'/'missed' for an expected note, else None.'''
        if not self.enabled or self._pass is None:
            return None
        return self._pass.state(start_s, note)

    @property
    def _loop_length(self) -> float:
        return self._loop[1] - self._loop[0]

    def _loop_pass(self) -> ScoredPass:
        return ScoredPass.of(self._expected, *self._loop)

    def _next_pass(self) -> None:
        self._close_previous()
        self._previous = self._pass
        self._pass = self._upcoming or self._loop_pass()
        self._upcoming = None
        self._judge_from = self._loop[0]
        self.pass_number += 1

    def _close_previous(self) -> None:
        if self._previous:
            self._previous.expire(float('inf'))
            self.last_score = self._previous.score
            self._previous = None

    def _judge(self, at: float, note: int, position: float, scale: float) -> bool:
        tolerance = TOLERANCE_S * scale
        if self._loop:
            # It may have been pressed on the other side of a jump from `position`.
            if at - position > self._loop_length / 2:
                at -= self._loop_length
            elif position - at > self._loop_length / 2:
                at += self._loop_length
        if self._pass.press(at, note, scale):
            return True
        if self._previous and self._previous.press(at + self._loop_length, note, scale):
            return True
        if self._loop and at > self._loop[1] - tolerance:
            self._upcoming = self._upcoming or self._loop_pass()
            if self._upcoming.press(at - self._loop_length, note, scale):
                return True
        if at >= self._judge_from - tolerance:
            self._pass.count_wrong()
        return False
