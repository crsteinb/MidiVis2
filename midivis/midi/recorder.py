'''Tempo-map-aware MIDI recorder (Plan Part 3.2 / Part 4 Milestone 5).

Replaces the old MidiVis's MidiRecorder, whose tick conversion froze a single
tempo (microseconds/beat, captured once at arm() time) for the whole take --
correct only for a constant-tempo file, silently wrong for any note recorded
after a tempo-change boundary. This recorder instead converts every buffered
event through the file's real TempoMap (midi/model.py) via
`seconds_to_ticks(start_seconds + t_sec)`, the same tempo-aware conversion
already used everywhere else in the app (playback/seek/notation) -- not
`start_tick + naive_delta`, since a fixed tick-per-second rate is only valid
within a single tempo segment.

Workflow (unchanged from the old recorder):
    recorder.arm(path, track_name, channel_programs, tempo_map, start_seconds)
    recorder.start(initial_cc64)
    # ... record_note_on / record_note_off / record_control_change ...
    recorder.stop_and_save(quantize_grid, quantize_strength)
    recorder.discard()
'''
from __future__ import annotations

import os
import shutil
import threading
import time
from collections import deque
from enum import Enum, auto
from typing import Callable

import mido

from midivis.midi import quantize
from midivis.midi.model import TempoMap


class RecordState(Enum):
    IDLE = auto()
    ARMED = auto()
    RECORDING = auto()


class Recorder:
    def __init__(self) -> None:
        self._state: RecordState = RecordState.IDLE
        self._canonical_path: str | None = None
        self._work_path: str | None = None
        self._track_name: str = 'Recording'
        self._channel_programs: dict[int, int] = {}
        self._tempo_map: TempoMap | None = None
        self._start_seconds: float = 0.0
        self._t0: float = 0.0
        # [(t_sec, a, b, channel, kind)] kind in {'on', 'off', 'cc'}
        self._buffer: list[tuple[float, int, int, int, str]] = []
        self._lock = threading.Lock()
        self.on_state_change: Callable[[RecordState], None] | None = None

    # ── State ────────────────────────────────────────────────────────────

    @property
    def state(self) -> RecordState:
        return self._state

    @property
    def elapsed(self) -> float:
        if self._state == RecordState.RECORDING:
            return time.perf_counter() - self._t0
        return 0.0

    @property
    def start_tick(self) -> int:
        '''The absolute tick the recording started at (playhead position when
        armed) -- informational only; event conversion uses `_start_seconds`
        directly, not this.
        '''
        if self._tempo_map is None:
            return 0
        return self._tempo_map.seconds_to_ticks(self._start_seconds)

    # ── Arm / start / discard ────────────────────────────────────────────

    def arm(self, canonical_path: str, track_name: str, channel_programs: dict[int, int],
            tempo_map: TempoMap, start_seconds: float = 0.0) -> bool:
        '''Prepare a recording pass. Creates a `.work` copy of canonical_path.
        `start_seconds` is the playhead position (in the file's own timeline)
        recording begins at -- every subsequently-buffered event's absolute
        tick is `tempo_map.seconds_to_ticks(start_seconds + event_t_sec)`.
        Returns False if the working copy cannot be created.
        '''
        if self._state != RecordState.IDLE:
            return False
        work_path = canonical_path + '.work'
        try:
            shutil.copy2(canonical_path, work_path)
        except OSError as e:
            print(f'[Recorder] Failed to create working copy: {e}')
            return False

        self._canonical_path = canonical_path
        self._work_path = work_path
        self._track_name = track_name or 'Recording'
        self._channel_programs = dict(channel_programs)
        self._tempo_map = tempo_map
        self._start_seconds = start_seconds
        self._buffer = []
        self._state = RecordState.ARMED
        self._notify()
        return True

    def start(self, initial_cc64: dict[int, bool] | None = None) -> None:
        if self._state != RecordState.ARMED:
            return
        self._t0 = time.perf_counter()
        self._state = RecordState.RECORDING
        if initial_cc64:
            for ch, held in initial_cc64.items():
                if held:
                    self._buffer.append((0.0, 64, 127, ch, 'cc'))
        self._notify()

    def discard(self) -> None:
        '''Cancel arm or recording without saving.'''
        if self._state == RecordState.IDLE:
            return
        self._cleanup_work_file()
        self._state = RecordState.IDLE
        self._notify()

    # ── Event capture (called from input callbacks, possibly off-thread) ──

    def record_note_on(self, note: int, velocity: int, channel: int) -> None:
        self._record(note, velocity, channel, 'on')

    def record_note_off(self, note: int, velocity: int, channel: int) -> None:
        self._record(note, velocity, channel, 'off')

    def record_control_change(self, control: int, value: int, channel: int) -> None:
        self._record(control, value, channel, 'cc')

    def _record(self, a: int, b: int, channel: int, kind: str) -> None:
        if self._state != RecordState.RECORDING:
            return
        t = time.perf_counter() - self._t0
        with self._lock:
            self._buffer.append((t, a, b, channel, kind))

    # ── Save ─────────────────────────────────────────────────────────────

    def stop_and_save(self, quantize_grid: int = 0, quantize_strength: float = 0.0) -> bool:
        '''Stop recording, build a MIDI track from the buffer -- applying
        recording quantization if `quantize_grid` is set (see
        midi/quantize.quantize_recorded_note) -- append it to the working
        copy, and promote the working copy to canonical. Returns True on
        success (including the "nothing was recorded" case).
        '''
        if self._state != RecordState.RECORDING:
            return False
        self._state = RecordState.IDLE
        self._notify()

        with self._lock:
            buffer = list(self._buffer)
        if not buffer:
            self._cleanup_work_file()
            return True

        try:
            mf = mido.MidiFile(self._work_path)
        except Exception as e:
            print(f'[Recorder] Failed to read working copy: {e}')
            self._cleanup_work_file()
            return False

        track = mido.MidiTrack()
        track.name = self._track_name
        mf.tracks.append(track)
        track.append(mido.MetaMessage('track_name', name=self._track_name, time=0))
        for ch, prog in sorted(self._channel_programs.items()):
            track.append(mido.Message('program_change', channel=ch, program=prog, time=0))

        events = self._build_events(buffer, quantize_grid, quantize_strength)
        events.sort(key=lambda x: x[0])
        prev_tick = 0
        for abs_tick, msg in events:
            delta = max(0, abs_tick - prev_tick)
            track.append(msg.copy(time=delta))
            prev_tick = abs_tick
        track.append(mido.MetaMessage('end_of_track', time=0))

        try:
            mf.save(self._work_path)
            shutil.copy2(self._work_path, self._canonical_path)
        except Exception as e:
            print(f'[Recorder] Failed to save: {e}')
            self._cleanup_work_file()
            return False

        self._cleanup_work_file()
        return True

    def _build_events(self, buffer: list[tuple[float, int, int, int, str]],
                       quantize_grid: int, quantize_strength: float
                       ) -> list[tuple[int, mido.Message]]:
        '''Convert the raw (t_sec, a, b, channel, kind) buffer into absolute-
        tick MIDI messages via the file's real TempoMap. note_on/note_off are
        matched FIFO per (note, channel) -- same convention as
        midi/load.py's _events_to_notes -- so a note's onset and duration can
        be quantized together as one unit (Plan Part 3.2: onset and duration
        are snapped independently of each other, but as one pair per note,
        not as two unrelated raw tick positions).
        '''
        tpb = self._tempo_map.ticks_per_beat if self._tempo_map else 480

        def to_tick(t_sec: float) -> int:
            if self._tempo_map is None:
                return 0
            return self._tempo_map.seconds_to_ticks(self._start_seconds + t_sec)

        pending: dict[tuple[int, int], deque] = {}
        events: list[tuple[int, mido.Message]] = []
        for t_sec, a, b, channel, kind in buffer:
            tick = to_tick(t_sec)
            if kind == 'cc':
                events.append((tick, mido.Message(
                    'control_change', channel=channel, control=a, value=b, time=0)))
                continue
            key = (a, channel)
            if kind == 'on':
                pending.setdefault(key, deque()).append((tick, b))
            else:
                q = pending.get(key)
                if not q:
                    continue   # note-off with no matching on -- malformed input, drop
                onset_tick, velocity = q.popleft()
                if not q:
                    del pending[key]
                duration = max(1, tick - onset_tick)
                onset_tick, duration = quantize.quantize_recorded_note(
                    onset_tick, duration, tpb, quantize_grid, quantize_strength)
                events.append((onset_tick, mido.Message(
                    'note_on', channel=channel, note=a, velocity=velocity, time=0)))
                events.append((onset_tick + duration, mido.Message(
                    'note_off', channel=channel, note=a, velocity=0, time=0)))

        # Any note_on left unmatched (recording stopped mid-note) -- keep it,
        # unquantized, ending at the take's last converted tick.
        last_tick = max((t for t, _ in events), default=0)
        for (note, channel), q in pending.items():
            for onset_tick, velocity in q:
                events.append((onset_tick, mido.Message(
                    'note_on', channel=channel, note=note, velocity=velocity, time=0)))
                events.append((max(onset_tick + 1, last_tick), mido.Message(
                    'note_off', channel=channel, note=note, velocity=0, time=0)))
        return events

    # ── Helpers ──────────────────────────────────────────────────────────

    def _cleanup_work_file(self) -> None:
        if self._work_path:
            try:
                os.remove(self._work_path)
            except OSError:
                pass
        self._work_path = None

    def _notify(self) -> None:
        cb = self.on_state_change
        if cb is not None:
            try:
                cb(self._state)
            except Exception:
                pass
