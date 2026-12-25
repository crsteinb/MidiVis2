'''App: application state (Plan Part 3's app.py).

Milestone 2 kept this deliberately minimal ("load a file, play/pause/seek").
Milestone 3 grows it to match: track list + per-track mute, active-note
tracking for the bars view, and the metadata (bpm/time_sig/key_sig/
instruments) the properties panel needs — i.e. "feature parity with today's
app apart from traditional notation" per Plan Part 4, minus recording/MIDI
input (Milestone 5) and the notation engine (Milestone 4).

Playback mechanics (play/pause/seek/elapsed) still forward straight to the
injected AudioEngine, which owns the clock (Milestone 2's design). The one
addition there is `seek_preview()`: a visual-only position used while the
timeline is being dragged. The old App could just overwrite its own
wall-clock `elapsed` field for this; here `elapsed` is a property that reads
the engine, so there's no local field to freely overwrite. Instead
`_preview_elapsed`, when set, shadows the engine's clock for display and for
active-note computation without calling into the engine at all — only
`seek()` (drag release / click-to-seek) actually commits a position to the
engine and clears it.
'''
from __future__ import annotations

import os
import time

import mido

from midivis.audio.engine import AudioEngine, PlayerStatus
from midivis.input.manager import InputManager
from midivis.midi import analyze
from midivis.midi import channel_remap
from midivis.midi import load as midi_load
from midivis.midi.instruments import drum_kit_name, gm_name
from midivis.midi.model import MeterMap, TempoMap, Timeline
from midivis.midi import quantize
from midivis.midi.recorder import RecordState, Recorder
from midivis.notation import engraver
from midivis.notation.engraver import Engraving
from midivis.practice.hands import filter_notes
from midivis.practice.session import PracticeSession
from midivis.render.widgets.mini_keyboard import FIRST_NOTE, LAST_NOTE

# A count-in is one measure, but not of a 32/8 one.
_MAX_COUNT_IN_BEATS = 12


class App:
    def __init__(self, engine: AudioEngine | None) -> None:
        self.engine = engine
        # What the engine was last given to play, so set_engine() can hand it over.
        self._midi_bytes: bytes | None = None
        self.practice = PracticeSession()
        # practice.audio_filter() of what the engine has loaded.
        self._engine_filter: tuple | None = None
        self._last_elapsed: float | None = None   # to notice the engine looping
        self._scoring = False   # as of the latest update(); read by MIDI threads
        self.midi_path: str | None = None
        self.title: str = ''
        self.tempo_map: TempoMap | None = None
        self.meter: MeterMap | None = None
        self.timeline: Timeline | None = None
        self.total_dur: float = 0.0

        self.bpm: float = 120.0
        self.time_sig: tuple[int, int] = (4, 4)
        self.key_sig: str | None = None
        self.measure_times: list[tuple[int, float]] = []

        self.tracks: dict[int, str] = {}
        self.enabled_tracks: set[int] = set()
        self.track_channels: dict[int, set[int]] = {}
        self.instruments: dict[int, list[int]] = {}
        # Human-readable warnings from midi/channel_remap.py when a file has
        # more tracks than real MIDI channels can give each its own mute
        # group (>15 melodic tracks, or multiple drum tracks) -- see that
        # module's docstring. Empty in the common case.
        self.channel_remap_warnings: list[str] = []

        # (start_s, end_s, note, velocity, track_id) tuples — _all_note_events
        # is every note in the file; note_events is filtered to enabled_tracks
        # (what the bars view actually draws).
        self._all_note_events: list[tuple[float, float, int, int, int]] = []
        self.note_events: list[tuple[float, float, int, int, int]] = []
        # Flattened (time_s, kind, note, track_id) on/off events, sorted, used
        # to track active_notes incrementally during playback and by full
        # rebuild on seek — same two-mode approach as the old App.
        self._flat_events: list[tuple[float, int, int, int]] = []
        self._event_index = 0
        self.active_notes: set[int] = set()
        # How many currently-open instances of each note are sounding.
        # active_notes alone can't tell two overlapping/back-to-back
        # instances of the *same* pitch apart from one instance -- see
        # _apply_event's docstring for why that's a real bug, not a
        # hypothetical one.
        self._active_note_counts: dict[int, int] = {}

        self._preview_elapsed: float | None = None

        self.kb_notes: set[int] = set()
        # Live notes (computer keyboard, on-screen keys, MIDI keyboards) sound on
        # a channel the song doesn't use, so choosing an instrument for them,
        # pedalling, etc. never affects the song. In drum mode they go to the
        # percussion channel instead. See _live_channel.
        self._kb_channel = 0
        self._live_program = 0
        self._live_is_drum = False
        self._live_pedal = 0
        self._song_channels: set[int] = set()
        # {(source, note): channel it was started on}, so it's also stopped there
        # if the live channel changes while it's held.
        self._live_on: dict[tuple[str, int], int] = {}

        # Latest message for the user, see notify().
        self.notice = ''
        self.notice_time = 0.0

        # Milestone 5: recording + MIDI input. `input_manager` is assigned
        # externally by main.py (it needs bound methods on this App as
        # callbacks, so it can't be constructed before App exists) --
        # everything below is safe to use with it left None (e.g. in unit
        # tests that construct App directly).
        self.recorder = Recorder()
        self.input_manager: InputManager | None = None
        # Live notes currently sounding from any input source, keyed by role
        # -- feeds the on-screen keyboard's/drum-pad view's highlighting the
        # same way app.kb_notes already does for mouse clicks.
        self.input_notes: set[int] = set()
        self.drum_notes: set[int] = set()
        self._record_channel: int = 0
        self._rec_preview_name: str = gm_name(0)
        # Live-recording note overlay (bars view): notes currently held
        # -- (note, channel) -> (start_elapsed_sec, velocity) -- and notes
        # already released this recording pass -- (start_s, end_s, note,
        # velocity). Timestamps are in `elapsed` (absolute file-position)
        # seconds, same coordinate space as note_events, not seconds-since-
        # recording-started -- so the bars view can draw them with the exact
        # same (t - app.elapsed) * pps math it already uses for playback
        # notes, no special-casing needed there beyond a second loop.
        self._live_notes: dict[tuple[int, int], tuple[float, int]] = {}
        self._live_note_events: list[tuple[float, float, int, int]] = []

        self.sheet_zoom: float = 1.0
        self.bars_scroll: float = 0.0
        self.properties_expanded: bool = False

        self.view: str = 'bars'
        self.trad_scroll: float = 0.5
        self.engraving: Engraving | None = None
        # "Note accuracy threshold" for the traditional view (user-facing
        # setting: settings['notation']['snap_grid']) — see
        # midi/quantize.py's snap_note_span for what this actually does.
        # main.py sets this from settings before the first load(); changing
        # it afterward goes through set_notation_snap_grid() so the current
        # file's notation re-engraves without a full reload.
        self.notation_snap_grid: int = quantize.DEFAULT_SNAP_GRID

    @property
    def loaded(self) -> bool:
        return self.midi_path is not None

    @property
    def recording(self) -> bool:
        return self.recorder.state == RecordState.RECORDING

    def notify(self, message: str) -> None:
        '''Tell the user something went wrong. Drawn over the UI for a while (see
        render/toast.py); also printed.
        '''
        print(message)
        self.notice = message
        self.notice_time = time.monotonic()

    def load(self, path: str) -> bool:
        '''Open a file. If anything about it is unusable, nothing changes and the
        current file stays open.
        '''
        try:
            mid = mido.MidiFile(path, clip=True)
            if mid.type == 2:
                raise ValueError('type 2 (independent patterns) files are not supported')
            if not 0 < mid.ticks_per_beat < 0x8000:
                raise ValueError('files with SMPTE timing are not supported')

            tempo_map = TempoMap.from_midi(mid)
            meter = MeterMap.from_midi(mid)
            timeline = midi_load.load_timeline(mid, tempo_map)
            total_dur = mid.length
            note_events = [
                (tempo_map.ticks_to_seconds(ne.start_tick),
                 tempo_map.ticks_to_seconds(ne.end_tick),
                 ne.note, ne.velocity, ne.track_id)
                for ne in timeline.note_events
            ]
            tracks = midi_load.get_track_names(mid)
            track_channels = midi_load.get_track_channels(mid)
            instruments = midi_load.get_instruments(mid)
            bpm = analyze.get_tempo(mid)
            time_sig = analyze.get_time_signature(mid)
            key_sig = analyze.get_key_signature(mid) or analyze.detect_key_signature(mid)
            measure_times = midi_load.build_measure_times(tempo_map, meter, total_dur)
            engraving = engraver.engrave(
                timeline.note_events, tempo_map, meter, key_sig,
                grid_denominator=self.notation_snap_grid)

            remapped = channel_remap.remap(mid)
            track_channels.update(remapped.channels)
            midi_bytes = channel_remap.to_bytes(remapped.mid)
            self._release_live_notes()   # before the engine or live channel change
            if self.engine:
                self.engine.load(midi_bytes, tempo_map)
        except Exception as e:
            self.notify(f'Could not open {os.path.basename(path)}: {e}')
            return False

        same_song = path == self.midi_path
        self.midi_path = path
        self.title = os.path.basename(path)
        self.tempo_map, self.meter, self.timeline = tempo_map, meter, timeline
        self.total_dur = total_dur
        self._all_note_events = note_events
        self._flat_events = sorted(
            [(s, 0, note, tid) for (s, e, note, vel, tid) in note_events]
            + [(e, 1, note, tid) for (s, e, note, vel, tid) in note_events],
            key=lambda ev: (ev[0], ev[1]))
        self.tracks = tracks
        self.track_channels = track_channels
        self.instruments = instruments
        self.enabled_tracks = set(tracks)
        self.note_events = list(note_events)
        self.bpm, self.time_sig, self.key_sig = bpm, time_sig, key_sig
        self.measure_times = measure_times
        self.engraving = engraving
        self.channel_remap_warnings = remapped.warnings
        self._midi_bytes = midi_bytes

        self._preview_elapsed = None
        self._reset_playback()
        self._live_notes = {}
        self._live_note_events = []

        self._song_channels = {ne.channel for ne in timeline.note_events}
        if mid.type == 1:
            self._song_channels = set().union(*remapped.channels.values())
        self._kb_channel = self._pick_live_channel(remapped.mid)
        self._apply_live_voice()
        self._update_track_muting()
        self.practice.set_song(timeline, tracks, measure_times, total_dur, same_song)
        self._engine_filter = None
        self._apply_practice()
        return True

    def _load_into(self, engine: AudioEngine, position: float) -> None:
        '''Give `engine` the current song and everything that applies to it.'''
        midi_bytes = self._midi_bytes
        audio_filter = self.practice.audio_filter()
        if audio_filter is not None:
            midi_bytes = filter_notes(midi_bytes, self.practice.should_sound)
        engine.load(midi_bytes, self.tempo_map)
        self._engine_filter = audio_filter
        self._update_track_muting(engine)
        engine.set_tempo_scale(self._tempo_scale_for(engine))
        engine.set_loop(self._active_loop())
        engine.seek(position)
        self._apply_live_voice(engine)

    def set_engine(self, engine: AudioEngine) -> None:
        '''Swap audio engines mid-session, carrying over the loaded file,
        position, mutes and play/pause state. Takes ownership of `engine` and
        shuts the old one down. If the new one can't take over, shuts *it* down
        and raises, leaving the old one in place.
        '''
        old, was_playing = self.engine, self.playing
        try:
            if self._midi_bytes is not None:
                self._load_into(engine, max(0.0, self.elapsed))
            else:
                self._apply_live_voice(engine)
        except Exception:
            engine.shutdown()
            raise
        self.engine = engine
        if old:
            old.shutdown()
        if was_playing:
            self.play(count_in=False)

    def set_notation_snap_grid(self, grid_denominator: int) -> None:
        '''Change the traditional view's "note accuracy threshold" and
        re-engrave the current file immediately (if one is loaded) — a menu
        toggle should take effect right away, not just on the next file
        open. Cheap enough to do synchronously: engraving one file is a
        one-shot pass over its notes, not a per-frame cost.
        '''
        self.notation_snap_grid = grid_denominator
        if self.timeline is not None:
            self.engraving = engraver.engrave(
                self.timeline.note_events, self.tempo_map, self.meter, self.key_sig,
                grid_denominator=self.notation_snap_grid)

    # ------------------------------------------------------------------
    # Playback
    # ------------------------------------------------------------------

    @property
    def playing(self) -> bool:
        return bool(self.engine) and self.engine.get_status() == PlayerStatus.PLAYING

    @property
    def elapsed(self) -> float:
        if self._preview_elapsed is not None:
            return self._preview_elapsed
        if not self.engine:
            return 0.0
        return self.engine.get_clock_seconds()

    @property
    def heard_elapsed(self) -> float:
        '''`elapsed`, minus the output latency: what's audible right now.'''
        if self._preview_elapsed is not None or not self.engine:
            return self.elapsed
        return self.engine.get_heard_seconds()

    def play(self, count_in: bool = True) -> None:
        '''`count_in`: allow one, if practice mode has it on.'''
        if not self.loaded or not self.engine:
            return
        self._preview_elapsed = None
        # The tolerance covers engines that round positions to whole samples.
        loop = self._active_loop()
        if loop:
            if not loop[0] - 0.001 <= self.elapsed < loop[1] - 0.001:
                self.engine.seek(loop[0])
                self.practice.begin(loop[0])
        elif self.elapsed >= self.total_dur - 0.001:
            self.engine.stop()
            self._reset_playback()
        self._rebuild_active_notes()
        self._last_elapsed = None
        if not self.playing:
            if self.elapsed == 0.0:   # the previous run's score stays up until now
                self.practice.begin(0.0)
            else:
                self.practice.resume(self.elapsed)
        self.engine.play(self._count_in_clicks() if count_in else ())
        # fluid_player resets the synth when it first starts a file.
        self._apply_live_voice()

    # A take is only meaningful against a song that keeps running, so the
    # transport is locked while recording; stop_recording() ends both.

    def pause(self) -> None:
        if not self.engine or self.recording:
            return
        self.engine.pause()

    def seek(self, seconds: float) -> None:
        if self.recording:
            return
        self._preview_elapsed = None
        if not self.engine:
            return
        seconds = max(0.0, min(seconds, self.total_dur))
        loop = self._active_loop()
        if loop and self.playing and not loop[0] <= seconds < loop[1]:
            seconds = loop[0]   # as play() does
        self.engine.seek(seconds)
        self._last_elapsed = None
        self._rebuild_active_notes()
        self.practice.begin(seconds)

    def seek_preview(self, seconds: float) -> None:
        '''Visual-only position update — used during timeline drag, without
        calling into the engine (see the module docstring).
        '''
        if self.recording:
            return
        self._preview_elapsed = max(0.0, min(seconds, self.total_dur))
        self._rebuild_active_notes()

    def update(self) -> None:
        '''Poll for song-end, and otherwise advance active_notes forward to
        match elapsed. Checks get_status() directly rather than gating on
        self.playing — see Milestone 2's Status notes on why that gate is
        wrong (playing is already False the instant status flips to DONE).

        While actively recording, DONE is *not* treated as song-end: the
        engine's wall clock keeps advancing regardless (nothing paused it),
        and live input still reaches the synth directly via note_on/off --
        bypassing the finished player -- so recording naturally continues
        past the file's original length. `_extend_for_recording` grows
        `total_dur`/`measure_times` to match instead of leaving the timeline
        UI stuck at the file's old end.
        '''
        self._scoring = self.practice.enabled and self.playing and not self.recording
        if self.engine and self.engine.get_status() == PlayerStatus.DONE:
            if self.recorder.state == RecordState.RECORDING:
                self._extend_for_recording()
            elif self._active_loop():
                self._loop_by_seeking()   # the loop goes up to the song's very end
            else:
                self.practice.finish(self.tempo_scale)
                self.engine.stop()
                self._reset_playback()
                return
        if self._preview_elapsed is not None:
            return   # frozen at the drag-preview position; nothing to advance
        elapsed = self.elapsed
        if self.playing:
            loop = self._active_loop()
            if loop:
                if (self._last_elapsed is not None
                        and self._last_elapsed - elapsed > (loop[1] - loop[0]) / 2):
                    self._rebuild_active_notes()   # the engine jumped back
                elif not self.engine.practice_timing and elapsed >= loop[1]:
                    self._loop_by_seeking()
                    elapsed = self.elapsed
            self._last_elapsed = elapsed
            if self._scoring:
                self.practice.update(self.heard_elapsed, self.tempo_scale)
        while (self._event_index < len(self._flat_events)
               and self._flat_events[self._event_index][0] <= elapsed):
            _, kind, note, track_id = self._flat_events[self._event_index]
            if track_id in self.enabled_tracks:
                self._apply_event(kind, note)
            self._event_index += 1

    def _apply_event(self, kind: int, note: int) -> None:
        '''Update active_notes for one on/off event, tracking a per-note
        open-instance count rather than a bare boolean.

        A single track can absolutely retrigger the same pitch before its
        previous sounding has ended (legato/overlapping releases in a real
        performance, or two note-on events for the same note whose note-offs
        arrive out of the "obvious" order) — midi/load.py's
        _events_to_notes already models this correctly with a FIFO per
        (note, channel, track), producing two overlapping/back-to-back
        NoteEvents for the same pitch. But a plain `set[int]` can't
        represent "two instances of note 60 are open" as anything other
        than "note 60 is open" — so the first instance's note-off call
        (`discard`) incorrectly turned the note off even while a second,
        still-sounding instance was in progress (reported: notes losing
        their highlight before the note actually ends, or a stale highlight
        outliving what the bars view drew for it). Counting open instances
        per note fixes this: the note only leaves active_notes when its
        count reaches zero.
        '''
        if kind == 0:
            self._active_note_counts[note] = self._active_note_counts.get(note, 0) + 1
            self.active_notes.add(note)
        else:
            remaining = self._active_note_counts.get(note, 0) - 1
            if remaining <= 0:
                self._active_note_counts.pop(note, None)
                self.active_notes.discard(note)
            else:
                self._active_note_counts[note] = remaining

    def _reset_playback(self) -> None:
        self._event_index = 0
        self.active_notes = set()
        self._active_note_counts = {}

    def _rebuild_active_notes(self) -> None:
        '''Recompute active_notes for the current position, after a jump or a
        change of enabled tracks. Sets _event_index in the same pass, from the same
        clock reading, so update() continues exactly where this left off.
        '''
        self._reset_playback()
        now = self.elapsed
        for t, kind, note, track_id in self._flat_events:
            if t > now:
                break
            self._event_index += 1
            if track_id in self.enabled_tracks:
                self._apply_event(kind, note)

    # ------------------------------------------------------------------
    # Practice mode
    # ------------------------------------------------------------------

    @property
    def tempo_scale(self) -> float:
        '''The speed the song actually plays at, 1.0 = as written.'''
        return self._tempo_scale_for(self.engine)

    def _tempo_scale_for(self, engine: AudioEngine | None) -> float:
        if engine is None or not engine.practice_timing or not self.practice.enabled:
            return 1.0
        return self.practice.tempo_percent / 100

    def set_practice_enabled(self, enabled: bool) -> None:
        if self.change_practice(enabled=enabled) and enabled and self.bars_scroll == 0.0:
            # The practice slot halves the bars view, which starts scrolled to the
            # highest notes. Unless the user has scrolled it, show the song's.
            pitches = [n[2] for n in self.practice.notes]
            if pitches:
                middle = (min(pitches) + max(pitches)) / 2
                self.bars_scroll = max(0.0, min(1.0, (LAST_NOTE - middle) / (LAST_NOTE - FIRST_NOTE)))

    def change_practice(self, **changes) -> bool:
        '''Change PracticeSession settings and put them into effect.'''
        if self.recorder.state != RecordState.IDLE:
            self.notify('Practice settings can\'t be changed while recording.')
            return False
        self.practice.configure(**changes)
        self._apply_practice(restart=bool(changes.keys() - {'tempo_percent', 'count_in'}))
        return True

    def _apply_practice(self, restart: bool = True) -> None:
        if not self.engine or self._midi_bytes is None:
            return
        if self.recorder.state != RecordState.IDLE:
            return   # reloading would break the take; applied again when it ends
        if self.practice.audio_filter() != self._engine_filter:
            was_playing = self.playing
            self.engine.pause()   # also settles the position if counting in
            self._release_live_notes()   # loading resets the synth
            self._load_into(self.engine, self.elapsed)
            if was_playing:
                self.play(count_in=False)
        self.engine.set_tempo_scale(self.tempo_scale)
        loop = self._active_loop()
        self.engine.set_loop(loop)
        if restart:
            if loop and self.playing and not loop[0] <= self.elapsed < loop[1]:
                self.seek(loop[0])
            else:
                self.practice.begin(max(0.0, self.elapsed))

    def _active_loop(self) -> tuple[float, float] | None:
        # A take is recorded straight through.
        return self.practice.loop_seconds if self.recorder.state == RecordState.IDLE else None

    def _loop_by_seeking(self) -> None:
        start = self._active_loop()[0]
        if self.engine.get_status() == PlayerStatus.DONE:
            # fluid_player would audibly restart from the top; its play() hides that.
            self.engine.pause()
            self.engine.seek(start)
            self.engine.play()
        else:
            self.engine.seek(start)
        self._rebuild_active_notes()

    def _count_in_clicks(self) -> list[tuple[float, bool]]:
        '''One measure of beats leading up to the current position.'''
        if not (self.practice.enabled and self.practice.count_in
                and self.engine.practice_timing) or self.playing:
            return []
        # Rounded up a tick: on a barline, it's the measure that starts there.
        tick = self.tempo_map.seconds_to_ticks(self.elapsed) + 1
        num, den = self.meter.signature_at(tick)
        beat = self.tempo_map.tempo_at_tick(tick) / 1e6 * 4 / den
        n = min(num, _MAX_COUNT_IN_BEATS)
        return [((n - i) * beat, i == 0) for i in range(n)]

    def _score_press(self, note: int) -> None:
        '''Any thread. Must come before anything slow, so the time is right.'''
        engine = self.engine
        self.practice.feedback.pop(note, None)
        if engine and self._scoring:
            self.practice.press(engine.get_heard_seconds(), note)

    def _extend_for_recording(self) -> None:
        measure = analyze.measure_seconds(self.bpm, self.time_sig)
        if self.total_dur < self.elapsed + measure * 4:
            self.total_dur = self.elapsed + measure * 8
            self.measure_times = midi_load.build_measure_times(
                self.tempo_map, self.meter, self.total_dur)

    # ------------------------------------------------------------------
    # Recording
    # ------------------------------------------------------------------

    def arm_recording(self, track_name: str, channel: int, program: int) -> bool:
        '''Prepare a recording pass on `channel` (drum tracks always use
        channel_remap.DRUM_CHANNEL). Recording starts at the current
        playhead position (`self.elapsed`) -- the actual tempo-map-aware
        conversion happens inside Recorder itself, not here.
        '''
        if not self.loaded or self.tempo_map is None or self.recorder.state != RecordState.IDLE:
            return False
        self._record_channel = channel
        self._live_notes = {}
        self._live_note_events = []
        ok = self.recorder.arm(self.midi_path, track_name, {channel: program},
                               self.tempo_map, start_seconds=self.elapsed)
        if not ok:
            self.notify(self.recorder.last_error)
        return ok

    def start_recording(self) -> bool:
        if self.recorder.state != RecordState.ARMED:
            return False
        # Playback first: starting it can take a moment, or rewind from the end,
        # and the take is timed by the engine's clock.
        clock = None
        if self.engine:
            self.engine.set_loop(None)
            if not self.playing:
                self.play(count_in=False)
            if self.engine.get_status() == PlayerStatus.READY:
                self.discard_recording()
                self.notify('Cannot record: playback did not start (no audio device?)')
                return False
            clock = self.engine.get_clock_seconds
        pedal_down = bool(self.input_manager) and any(
            self.input_manager.get_cc64_state().values())
        self.recorder.start({self._record_channel: pedal_down}, clock)
        if self.input_manager:
            self.input_manager.set_record_callbacks(
                self._on_record_note_on, self._on_record_note_off,
                self.recorder.record_control_change, record_channel=self._record_channel)
        return True

    def discard_recording(self) -> None:
        self.recorder.discard()
        self._apply_practice()   # looping was off
        if self.input_manager:
            self.input_manager.set_record_callbacks(None, None)
        self.restore_preview()
        self._live_notes = {}
        self._live_note_events = []

    def stop_recording(self, quantize_grid: int = 0, quantize_strength: float = 0.0) -> bool:
        '''Stop an active recording, quantize + save, and reload the file so
        the new track shows up everywhere (track list, notation, playback).
        No-op (returns False) if nothing is currently recording.
        '''
        if self.recorder.state != RecordState.RECORDING:
            return False
        if self.input_manager:
            self.input_manager.set_record_callbacks(None, None)
        self.restore_preview()
        ok = self.recorder.stop_and_save(quantize_grid, quantize_strength)
        if ok:
            self.load(self.midi_path)
        else:
            self.pause()
            self._apply_practice()
            self._live_notes = {}
            self._live_note_events = []
            self.notify(self.recorder.last_error)
        return ok

    def _on_record_note_on(self, note: int, velocity: int, channel: int) -> None:
        self.recorder.record_note_on(note, velocity, channel)
        self._live_notes[(note, channel)] = (self.elapsed, velocity)

    def _on_record_note_off(self, note: int, velocity: int, channel: int) -> None:
        self.recorder.record_note_off(note, velocity, channel)
        started = self._live_notes.pop((note, channel), None)
        if started is not None:
            start_s, vel = started
            end_s = max(start_s, self.elapsed)
            self._live_note_events.append((start_s, end_s, note, vel))

    def preview_instrument(self, channel: int, program: int, is_drum: bool) -> None:
        '''Called by the record-arm panel as the user changes channel/program: play
        live notes with the instrument about to be recorded. `channel` is only
        where they'll be *recorded*; they're heard on the live channel.
        '''
        self._set_live_voice(program, is_drum)
        self._rec_preview_name = drum_kit_name(program) if is_drum else gm_name(program)

    def restore_preview(self) -> None:
        self._set_live_voice(0, False)
        self._rec_preview_name = gm_name(0)

    # ------------------------------------------------------------------
    # Live notes (computer keyboard / on-screen keys / hardware / drum pads).
    # The input_*, drum_* and live_cc methods may be called from MIDI driver
    # threads, and the engine may be swapped meanwhile: read self.engine once.
    # ------------------------------------------------------------------

    @property
    def _live_channel(self) -> int:
        return channel_remap.DRUM_CHANNEL if self._live_is_drum else self._kb_channel

    def _pick_live_channel(self, mid: mido.MidiFile) -> int:
        '''A channel the file never mentions, or at least has no notes on. If all
        15 have notes, live notes have to share one.
        '''
        mentioned = {m.channel for t in mid.tracks for m in t if hasattr(m, 'channel')}
        melodic = [ch for ch in range(15, -1, -1) if ch != channel_remap.DRUM_CHANNEL]
        for used in (mentioned, self._song_channels):
            for ch in melodic:
                if ch not in used:
                    return ch
        return 0

    def _set_live_voice(self, program: int, is_drum: bool) -> None:
        if is_drum != self._live_is_drum:
            self._release_live_notes()
        self._live_program, self._live_is_drum = program, is_drum
        self._apply_live_voice()

    def _apply_live_voice(self, engine: AudioEngine | None = None) -> None:
        engine = engine or self.engine
        if not engine:
            return
        # There's only one percussion channel. If the song uses it, its kit wins.
        if self._live_channel not in self._song_channels:
            engine.program_change(self._live_channel, self._live_program)

    def _live_note_on(self, source: str, channel: int, note: int, velocity: int) -> None:
        self._live_on[source, note] = channel
        engine = self.engine
        if engine:
            engine.note_on(channel, note, velocity)

    def _live_note_off(self, source: str, note: int) -> None:
        channel = self._live_on.pop((source, note), None)
        engine = self.engine
        if engine and channel is not None:
            engine.note_off(channel, note)

    def _release_live_notes(self) -> None:
        for source, note in list(self._live_on):
            self._live_note_off(source, note)
        self.kb_notes = set()
        self.input_notes = set()
        self.drum_notes = set()
        if self._live_pedal:
            self.live_cc(0, 64, 0)

    def input_note_on(self, note: int, velocity: int = 100) -> None:
        self._score_press(note)
        self._live_note_on('input', self._live_channel, note, velocity)
        self.input_notes.add(note)

    def input_note_off(self, note: int) -> None:
        self._live_note_off('input', note)
        self.input_notes.discard(note)

    def drum_note_on(self, note: int, velocity: int = 100) -> None:
        self._live_note_on('drum', channel_remap.DRUM_CHANNEL, note, velocity)
        self.drum_notes.add(note)

    def drum_note_off(self, note: int) -> None:
        self._live_note_off('drum', note)
        self.drum_notes.discard(note)

    def live_cc(self, _device_channel: int, ctrl: int, value: int) -> None:
        '''Live CC passthrough (hardware sustain-pedal parity, Plan Part 3.7), sent
        to the channel live notes sound on rather than the device's own.
        '''
        if ctrl == 64:
            self._live_pedal = value
        engine = self.engine
        if engine:
            engine.cc(self._live_channel, ctrl, value)

    # ------------------------------------------------------------------
    # Track list / mute
    # ------------------------------------------------------------------

    def set_all_tracks(self, enabled: bool) -> None:
        self.enabled_tracks = set(self.tracks.keys()) if enabled else set()
        self._rebuild_filtered()

    def toggle_track(self, track_id: int) -> None:
        if track_id in self.enabled_tracks:
            self.enabled_tracks.discard(track_id)
        else:
            self.enabled_tracks.add(track_id)
        self._rebuild_filtered()

    def _rebuild_filtered(self) -> None:
        self.note_events = [e for e in self._all_note_events if e[4] in self.enabled_tracks]
        self._rebuild_active_notes()
        self._update_track_muting()
        self.practice.set_enabled_tracks(self.enabled_tracks)
        self._apply_practice()

    def _update_track_muting(self, engine: AudioEngine | None = None) -> None:
        engine = engine or self.engine
        if not engine:
            return
        for channels in self.track_channels.values():
            for ch in channels:
                ch_on = any(ch in self.track_channels.get(t, set()) for t in self.enabled_tracks)
                engine.set_channel_muted(ch, not ch_on)

    # ------------------------------------------------------------------
    # On-screen keyboard passthrough
    # ------------------------------------------------------------------

    def kb_note_on(self, note: int) -> None:
        self._score_press(note)
        self._live_note_on('kb', self._live_channel, note, 100)
        self.kb_notes.add(note)

    def kb_note_off(self, note: int) -> None:
        self._live_note_off('kb', note)
        self.kb_notes.discard(note)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def shutdown(self) -> None:
        # main.py ends a recording before quitting; this is for crashes.
        self.recorder.stop_and_save()
        self.recorder.discard()
        if self.input_manager:
            self.input_manager.stop()
        engine, self.engine = self.engine, None
        if engine:
            engine.shutdown()
