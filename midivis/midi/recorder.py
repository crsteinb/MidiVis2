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
    recorder.start(initial_cc64, clock)
    # ... record_note_on / record_note_off / record_control_change ...
    recorder.stop_and_save(quantize_grid, quantize_strength)
    recorder.discard()

`clock` returns the song position in seconds. Using the audio engine's (rather than
timing the take separately) is what makes notes land where the user saw and heard
them.

A take can't be played again, so it is never thrown away because of an error: if it
can't be added to the file, it's saved as a MIDI file of its own (see _rescue), and
the original file is only ever replaced by a complete new one.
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

from midivis import settings
from midivis.midi import quantize
from midivis.midi.load import encode_text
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
        self._clock: Callable[[], float] = time.perf_counter
        self._t0: float = 0.0   # clock at start()
        self.last_error: str = ''   # user-facing; set when arm()/stop_and_save() fail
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
            return max(0.0, self._clock() - self._t0)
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
        # Find out now, not after the performance, if the result can't be saved.
        work_path = canonical_path + '.work'
        try:
            with open(canonical_path, 'r+b'):
                pass
            shutil.copyfile(canonical_path, work_path)
        except OSError as e:
            self.last_error = f'Cannot record into this file: {e.strerror or e}'
            print(f'[Recorder] {self.last_error}')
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

    def start(self, initial_cc64: dict[int, bool] | None = None,
              clock: Callable[[], float] | None = None) -> None:
        '''`clock` defaults to real time counted from the armed position.'''
        if self._state != RecordState.ARMED:
            return
        if clock is None:
            t0 = time.perf_counter() - self._start_seconds
            clock = lambda: time.perf_counter() - t0   # noqa: E731
        self._clock = clock
        self._t0 = clock()
        self._state = RecordState.RECORDING
        if initial_cc64:
            for ch, held in initial_cc64.items():
                if held:
                    self._buffer.append((self._t0 - self._start_seconds, 64, 127, ch, 'cc'))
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
        t = self._clock() - self._start_seconds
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
        end_seconds = self._clock()
        self._state = RecordState.IDLE
        self._notify()

        with self._lock:
            buffer = list(self._buffer)
        if not buffer:
            self._cleanup_work_file()
            return True

        track = mido.MidiTrack()
        track.append(mido.MetaMessage('track_name', name=encode_text(self._track_name), time=0))
        for ch, prog in sorted(self._channel_programs.items()):
            track.append(mido.Message('program_change', channel=ch, program=prog, time=0))

        events = self._build_events(
            buffer, quantize_grid, quantize_strength,
            max(0, self._tempo_map.seconds_to_ticks(end_seconds)))
        events.sort(key=lambda x: x[0])
        prev_tick = 0
        for abs_tick, msg in events:
            delta = max(0, abs_tick - prev_tick)
            track.append(msg.copy(time=delta))
            prev_tick = abs_tick
        track.append(mido.MetaMessage('end_of_track', time=0))

        try:
            # clip: accept what App.load accepts
            mf = mido.MidiFile(self._work_path, clip=True)
            if mf.type == 0:
                _convert_to_type_1(mf)
            mf.tracks.append(track)
            _save_durably(mf, self._work_path)
            os.replace(self._work_path, self._canonical_path)
        except Exception as e:
            print(f'[Recorder] Failed to save: {e}')
            self._rescue(track, e)
            return False

        self._work_path = None
        return True

    def _rescue(self, track: mido.MidiTrack, error: Exception) -> None:
        '''The take couldn't be added to the song: save it by itself, with the
        song's tempo map so its timing is intact, next to the song or failing that
        in the settings folder.
        '''
        self._cleanup_work_file()
        mf = mido.MidiFile(type=1, ticks_per_beat=self._tempo_map.ticks_per_beat)
        tempo = mido.MidiTrack()
        tick = 0
        for change in self._tempo_map.changes:
            tempo.append(mido.MetaMessage(
                'set_tempo', tempo=change.tempo_us, time=change.tick - tick))
            tick = change.tick
        mf.tracks += [tempo, track]

        folder, name = os.path.split(self._canonical_path)
        stem = os.path.splitext(name)[0]
        for target in (folder, settings.SETTINGS_DIR):
            try:
                os.makedirs(target or '.', exist_ok=True)
                n = 1
                while os.path.exists(
                        path := os.path.join(target, f'{stem} - recovered take {n}.mid')):
                    n += 1
                _save_durably(mf, path)
            except Exception as e:
                print(f'[Recorder] Could not save the take to {target}: {e}')
                continue
            self.last_error = f'Could not add the take to the song ({error}). Saved it as {path}'
            print(f'[Recorder] {self.last_error}')
            return
        self.last_error = f'The take could not be saved anywhere: {error}'

    def _build_events(self, buffer: list[tuple[float, int, int, int, str]],
                       quantize_grid: int, quantize_strength: float, end_tick: int = 0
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
            return max(0, self._tempo_map.seconds_to_ticks(self._start_seconds + t_sec))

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
        # unquantized, held until recording stopped (end_tick).
        last_tick = max((t for t, _ in events), default=0)
        last_tick = max(last_tick, end_tick)
        # Likewise a pedal still down: left there, it would sustain everything after.
        pedal: dict[int, int] = {}
        for _, msg in events:
            if msg.type == 'control_change' and msg.control == 64:
                pedal[msg.channel] = msg.value
        for (note, channel), q in pending.items():
            for onset_tick, velocity in q:
                events.append((onset_tick, mido.Message(
                    'note_on', channel=channel, note=note, velocity=velocity, time=0)))
                events.append((max(onset_tick + 1, last_tick), mido.Message(
                    'note_off', channel=channel, note=note, velocity=0, time=0)))
        last_tick = max((t for t, _ in events), default=0)
        for channel, value in pedal.items():
            if value >= 64:
                events.append((last_tick, mido.Message(
                    'control_change', channel=channel, control=64, value=0, time=0)))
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


def _save_durably(mf: mido.MidiFile, path: str) -> None:
    with open(path, 'wb') as f:
        mf.save(file=f)
        f.flush()
        os.fsync(f.fileno())


def _convert_to_type_1(mf: mido.MidiFile) -> None:
    '''Split a type 0 file's one track into a track of meta/sysex events plus one
    per channel, since type 0 has no room for another track.
    '''
    shared = mido.MidiTrack()
    by_channel: dict[int, mido.MidiTrack] = {}
    last_tick: dict[int, int] = {}
    tick = 0
    for msg in mido.merge_tracks(mf.tracks):
        tick += msg.time
        if msg.type == 'end_of_track':
            continue
        ch = getattr(msg, 'channel', None)
        if ch is None:
            track = shared
        elif ch in by_channel:
            track = by_channel[ch]
        else:
            track = by_channel[ch] = mido.MidiTrack()
            track.append(mido.MetaMessage('track_name', name=f'Channel {ch + 1}', time=0))
        track.append(msg.copy(time=tick - last_tick.get(ch, 0)))
        last_tick[ch] = tick
    # Keep the song's full length, trailing silence included.
    shared.append(mido.MetaMessage('end_of_track', time=tick - last_tick.get(None, 0)))
    mf.type = 1
    mf.tracks[:] = [shared] + [by_channel[ch] for ch in sorted(by_channel)]
