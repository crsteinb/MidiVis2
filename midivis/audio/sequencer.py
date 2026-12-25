'''SequencerBackend: our own sample-accurate sequencer (Plan Part 3.1).

Never touches fluid_player. FluidSynth is used purely as a sound generator: we
own the output stream (PortAudio, see devices.py), and its callback alternates
between "send the MIDI events due at this frame" and "render up to the next
event". Position is just a frame counter advanced by that callback, so:

- seek is a plain assignment of that counter -- none of fluid_player's
  play-then-async-seek race (FluidPlayerBackend._silent_play_seek and its retry
  loop have no equivalent here because there is nothing to work around);
- get_clock_seconds() is frames rendered / sample rate. If audio stalls, the
  clock stalls with it instead of marching on silently.

Precision: FluidSynth itself renders in 64-frame blocks and applies events at
block starts, so an event sounds at most 64 frames (~1.3ms at 48kHz) after its
exact frame. That error is per-event and never accumulates.

Time: three units. *Song seconds* are what every public method takes and returns.
*Frames* are what gets rendered: song seconds / tempo scale * sample rate, so
changing the practice tempo just recomputes the frame of every event (pitch is
unaffected: notes are re-synthesized, not stretched). While a loop repeats, _pos
jumps back, so the clock runs on *unwrapped* frames, which don't (see _Clock).

Threading: four rules, all load-bearing.
1. The callback holds the GIL for its whole duration (it uses the `rt` PyDLL
   function table). A normal ctypes call drops the GIL, and getting it back can
   take a full switch interval (5ms) *per call* while the main thread is drawing
   -- several of those in one 10ms block is an audible dropout.
2. Every other thread uses the normal `fn` table, which does drop the GIL.
   FluidSynth's internal mutex may be held by either side; if a non-callback
   thread kept the GIL while waiting for it, the two could deadlock.
3. `_lock` guards the transport state and is held by the callback throughout.
   Never call into the synth from another thread while holding it.
4. Live input arrives on MIDI driver threads that can outlast this engine (the
   app swaps engines while they play). `_live_lock` covers those calls and
   deletion of the synth. The callback never takes it.

Known limitation: pygame.event.get() keeps the GIL for as long as the user holds
or drags the window's title bar or border on Windows, so audio pauses until they
let go (as does fluid_player's, whose playback callback is Python too).
'''
from __future__ import annotations

import bisect
import ctypes
import io
import threading
import time
from collections.abc import Sequence

import mido

from midivis.audio import devices
from midivis.audio import fluidsynth_ffi as ffi_mod
from midivis.audio.engine import PlayerStatus
from midivis.midi.model import TempoMap

_PEDALS = (64, 66)   # sustain, sostenuto: both keep released notes sounding

# Controllers whose effect depends on the order they're sent in relative to each
# other or to program changes: bank select, data entry, (N)RPN, reset-all,
# omni/mono/poly modes.
_ORDERED_CCS = frozenset({0, 32, 6, 38, 96, 97, 98, 99, 100, 101, 121, 124, 125, 126, 127})
_SILENCING_CCS = frozenset({120, 123})


def to_frame(seconds: float, sample_rate: int, scale: float = 1.0) -> int:
    return round(seconds / scale * sample_rate)


def read_events(midi_bytes: bytes,
                tempo_map: TempoMap) -> tuple[list[float], list[mido.Message], float]:
    '''Flatten a MIDI file to (seconds, messages, end): parallel lists sorted by
    time, simultaneous events kept in track order (the order fluid_player sends
    them in). `end` is the file's last event of any kind, including end_of_track,
    matching when fluid_player reports DONE.
    '''
    mid = mido.MidiFile(file=io.BytesIO(midi_bytes), clip=True)
    timed = []
    end_tick = 0
    for track in mid.tracks:
        tick = 0
        for msg in track:
            tick += msg.time
            if not msg.is_meta:
                timed.append((tick, msg))
        end_tick = max(end_tick, tick)
    timed.sort(key=lambda e: e[0])   # stable: keeps track order within a tick
    return ([tempo_map.ticks_to_seconds(t) for t, _ in timed], [m for _, m in timed],
            tempo_map.ticks_to_seconds(end_tick))


def build_events(midi_bytes: bytes, tempo_map: TempoMap,
                 sample_rate: int) -> tuple[list[int], list[mido.Message], int]:
    '''read_events() at normal tempo, in frames.'''
    seconds, messages, end = read_events(midi_bytes, tempo_map)
    return ([to_frame(t, sample_rate) for t in seconds], messages, to_frame(end, sample_rate))


def chase_events(messages: list[mido.Message]) -> list[mido.Message]:
    '''The non-note events needed to put a freshly reset synth into the state it
    would have after `messages` played (programs, volumes, pedal, bends...).

    Superseded values are dropped so seeking late into a file with dense
    controller sweeps stays cheap; order-dependent ones are all kept. What's
    kept stays in its original order, so e.g. a reset-all-controllers still
    only affects what came before it.
    '''
    keep = []
    seen = set()
    for msg in reversed(messages):
        kind = msg.type
        if kind in ('program_change', 'sysex'):
            keep.append(msg)
        elif kind == 'control_change':
            if msg.control in _SILENCING_CCS:
                continue
            key = (kind, msg.channel, msg.control)
            if msg.control in _ORDERED_CCS:
                keep.append(msg)
            elif key not in seen:
                seen.add(key)
                keep.append(msg)
        elif kind in ('pitchwheel', 'aftertouch'):
            key = (kind, msg.channel)
            if key not in seen:
                seen.add(key)
                keep.append(msg)
    keep.reverse()
    return keep


# What FluidSynth starts these controllers at; reset-all-controllers skips them.
_CC_DEFAULTS = {7: 100, 8: 64, 10: 64}


def loop_events(before: list[mido.Message], inside: list[mido.Message]) -> list[mido.Message]:
    '''What to send on jumping back to a loop's start, after resetting the
    controllers of the song's channels: the state `before` left them in, plus
    defaults for whatever only `inside` the loop sets.

    No sysex: a reset would cut the notes the player is holding.
    '''
    chased = [m for m in chase_events(before) if m.type != 'sysex']
    have = {(m.type, m.channel, getattr(m, 'control', None)) for m in chased}
    defaults = []
    for m in inside:
        key = (m.type, getattr(m, 'channel', None), getattr(m, 'control', None))
        if key in have:
            continue
        if m.type == 'program_change':
            defaults.append(m.copy(program=0))
        elif m.type == 'control_change' and m.control in _CC_DEFAULTS:
            defaults.append(m.copy(value=_CC_DEFAULTS[m.control]))
        else:
            continue
        have.add(key)
    return defaults + chased


# Count-in clicks: GM percussion.
_CLICK_CHANNEL = 9
_CLICK_ACCENT, _CLICK = (76, 120), (77, 100)   # high/low wood block, velocity

# Clock smoothing (see get_clock_seconds). Blocks arrive in bursts of up to a
# couple at a time, so each one only nudges the clock's phase by _CLOCK_SLEW of
# the difference; beyond _CLOCK_SLACK_S it's a real stall, not jitter.
_CLOCK_SLEW = 0.1
_CLOCK_SLACK_S = 0.03


class _Clock:
    '''The position since the latest play, seek or tempo change. Replaced whole at
    each of those, so a MIDI thread that is halfway through reading the old one
    can't disturb the new one.

    Everything here is in unwrapped frames / sample rate ("time"): it keeps
    increasing when a loop jumps back. `segments` maps it to positions.
    '''

    def __init__(self, position: float, scale: float) -> None:
        self.scale = scale
        # (time minus perf_counter(), time rendered so far), as of the latest block;
        # None until the first. Replaced whole, so readers need no lock.
        self.anchor: tuple[float, float] | None = None
        self.floor = position   # latest time reported
        # (time, position) at the start and at each jump. Only the latest few.
        self.segments: tuple[tuple[float, float], ...] = ((position, position),)

    def rendered(self, start: float, end: float) -> None:
        offset = start - time.perf_counter()
        if self.anchor is not None:
            error = offset - self.anchor[0]
            if abs(error) < _CLOCK_SLACK_S:
                offset = self.anchor[0] + error * _CLOCK_SLEW
        self.anchor = (offset, end)

    def jumped(self, at: float, to: float) -> None:
        self.segments = (*self.segments[-7:], (at, to))

    def now(self) -> float:
        if self.anchor is not None:
            offset, rendered = self.anchor
            self.floor = max(self.floor, min(
                time.perf_counter() + offset, rendered + _CLOCK_SLACK_S))
        return self.floor

    def song_seconds(self, at: float) -> float:
        '''Times before the first segment give its start.'''
        for start, position in reversed(self.segments):
            if at >= start:
                return (position + at - start) * self.scale
        return self.segments[0][1] * self.scale


class SequencerBackend:
    backend_id = 'sequencer'
    practice_timing = True

    def __init__(self, ffi: ffi_mod.FluidSynthFFI, synth, sample_rate: int) -> None:
        '''Wires up an existing synth without opening an audio device. The app
        uses create(); tests and offline rendering use this plus render().
        '''
        self._ffi = ffi
        self._synth = synth
        self._settings = None
        self._stream = None
        self.sample_rate = sample_rate
        self.device_name = ''
        self.underruns = 0        # detected dropouts, see _callback
        self._reported_underruns = 0
        self._last_callback: float | None = None

        self._lock = threading.Lock()
        self._live_lock = threading.Lock()
        self._scale = 1.0      # tempo: 0.5 = half speed
        self._seconds: list[float] = []   # parallel to _messages; _frames is derived
        self._end_seconds = 0.0
        self._frames: list[int] = []
        self._messages: list[mido.Message] = []
        self._end_frame = 0
        self._loaded = False
        self._channels: set[int] = set()   # channels the loaded file uses
        self._pos = 0          # next frame to render; before the start in a count-in
        self._unwrapped = 0    # the same, not counting jumps back by the loop
        self._cursor = 0       # next index into _frames/_messages
        self._running = False
        self._muted = 0        # bit N set = channel N muted
        self._stale = True     # synth state doesn't correspond to _pos
        self._clock = _Clock(0.0, 1.0)
        self._loop_seconds: tuple[float, float] | None = None
        self._loop: tuple[int, int] | None = None   # the same in frames
        self._loop_cursor = 0
        self._loop_messages: list[mido.Message] = []   # see loop_events
        # Count-in: where the song starts, and the (frame, accent) clicks left.
        self._lead_to: int | None = None
        self._clicks: list[tuple[int, bool]] = []
        # Programs set through program_change(). On channels the file doesn't use
        # they're re-applied after anything that resets the synth.
        self._live_programs: dict[int, int] = {}
        # {(channel, pedal cc): value} lifted by pause(), put back by play().
        self._lifted_pedals: dict[tuple[int, int], int] = {}
        self._buf = (ctypes.c_float * 0)()

    @classmethod
    def create(cls, bin_dir: str, soundfont: str) -> 'SequencerBackend':
        '''Open the best available output device and build a synth at its native
        rate. Raises if no device can be opened. No other SequencerBackend may
        have its stream open.
        '''
        devices.refresh()
        ffi = ffi_mod.load(bin_dir)
        errors = []
        for device in devices.default_output_devices():
            self = None
            try:
                self = cls._create_on(ffi, soundfont, device)
                self._stream.start()
            except Exception as e:
                errors.append(f'{device.host_api}: {e}')
                if self is not None:
                    self.shutdown()
                continue
            print(f'[SequencerBackend] audio device: {self.device_name}, '
                  f'{self.sample_rate} Hz, latency {self._stream.latency * 1000:.0f}ms')
            return self
        raise RuntimeError('no audio output device could be opened: '
                           + ('; '.join(errors) or 'none found'))

    @classmethod
    def _create_on(cls, ffi, soundfont: str, device) -> 'SequencerBackend':
        settings, synth = ffi_mod.create_synth(ffi, soundfont, device.sample_rate)
        self = cls(ffi, synth, device.sample_rate)
        self._settings = settings
        self.device_name = f'{device.name} ({device.host_api})'
        try:
            self._stream = devices.open_output_stream(device, self._callback)
        except Exception:
            self.shutdown()
            raise
        return self

    # ------------------------------------------------------------------
    # Audio thread
    # ------------------------------------------------------------------

    def _callback(self, outdata, frames: int, time_info, status) -> None:
        # PortAudio doesn't report underflows on WASAPI, so also look for a gap
        # longer than everything that was buffered.
        now = time.perf_counter()
        gap = 0.0 if self._last_callback is None else now - self._last_callback
        self._last_callback = now
        if status or gap > frames / self.sample_rate + self._stream.latency:
            self.underruns += 1
        if len(self._buf) != frames * devices.CHANNELS:
            self._buf = (ctypes.c_float * (frames * devices.CHANNELS))()
        self.render(self._buf, frames)
        outdata[:] = memoryview(self._buf).cast('B')

    def render(self, buf, frames: int) -> None:
        '''Render the next `frames` frames of interleaved stereo float32 into
        `buf`, advancing the song if playing. When it isn't, the synth still
        renders, so live notes and release tails sound.
        '''
        write = self._ffi.rt['write_float']
        with self._lock:
            if not self._running:
                write(self._synth, frames, buf, 0, 2, buf, 1, 2)
                return
            rate, rt = self.sample_rate, self._ffi.rt
            self._clock.rendered(self._unwrapped / rate, (self._unwrapped + frames) / rate)
            events, n = self._frames, len(self._frames)
            done = 0
            while done < frames:
                if self._loop is not None and self._pos == self._loop[1]:
                    self._jump_back(rt)
                now = self._pos
                while self._clicks and self._clicks[0][0] <= now:
                    note, velocity = _CLICK_ACCENT if self._clicks.pop(0)[1] else _CLICK
                    rt['noteon'](self._synth, _CLICK_CHANNEL, note, velocity)
                while self._cursor < n and events[self._cursor] <= now:
                    self._send(self._messages[self._cursor], rt, self._muted)
                    self._cursor += 1
                count = frames - done
                if self._cursor < n:
                    count = min(count, events[self._cursor] - now)
                if self._clicks:
                    count = min(count, self._clicks[0][0] - now)
                if self._loop is not None and now < self._loop[1]:
                    count = min(count, self._loop[1] - now)
                write(self._synth, count, buf, done * 2, 2, buf, done * 2 + 1, 2)
                done += count
                self._pos += count
                self._unwrapped += count

    def _jump_back(self, fn: dict) -> None:
        '''From the loop's end to its start, on the audio thread. The song's notes are
        released, not cut, so the repeat is seamless; live notes aren't touched
        (unless the song uses every channel).
        '''
        for ch in self._channels:
            # Pedals first: resetting them along with the rest wouldn't release notes.
            for ctrl, value in ((64, 0), (66, 0), (121, 0)):
                fn['cc'](self._synth, ch, ctrl, value)
            fn['notes_off'](self._synth, ch)
        for msg in self._loop_messages:
            self._send(msg, fn)
        self._pos, self._cursor = self._loop[0], self._loop_cursor
        self._clock.jumped(self._unwrapped / self.sample_rate, self._pos / self.sample_rate)

    def _send(self, msg: mido.Message, fn: dict, muted: int = 0) -> None:
        kind, s = msg.type, self._synth
        if kind == 'note_on' and msg.velocity > 0:
            if not (muted >> msg.channel) & 1:
                fn['noteon'](s, msg.channel, msg.note, msg.velocity)
        elif kind in ('note_on', 'note_off'):
            fn['noteoff'](s, msg.channel, msg.note)
        elif kind == 'control_change':
            fn['cc'](s, msg.channel, msg.control, msg.value)
        elif kind == 'program_change':
            fn['prog'](s, msg.channel, msg.program)
        elif kind == 'pitchwheel':
            fn['pitch_bend'](s, msg.channel, msg.pitch + 8192)
        elif kind == 'aftertouch':
            fn['channel_pressure'](s, msg.channel, msg.value)
        elif kind == 'polytouch':
            fn['key_pressure'](s, msg.channel, msg.note, msg.value)
        elif kind == 'sysex':
            data = bytes(msg.data)
            fn['sysex'](s, data, len(data), None, None, None, 0)
            self._restore_live_programs(fn)   # it may have been a GM/GS/XG reset

    def _restore_live_programs(self, fn: dict) -> None:
        for ch, program in list(self._live_programs.items()):
            if ch not in self._channels:
                fn['prog'](self._synth, ch, program)

    # ------------------------------------------------------------------
    # Transport. Pattern throughout: halt under the lock (after which the
    # callback only renders, sending nothing), talk to the synth without it,
    # then resume under it.
    # ------------------------------------------------------------------

    def load(self, midi_bytes: bytes, tempo_map: TempoMap) -> None:
        seconds, messages, end = read_events(midi_bytes, tempo_map)
        frames = [self._to_frame(t) for t in seconds]
        self._halt()
        with self._lock:
            self._seconds, self._messages, self._end_seconds = seconds, messages, end
            self._frames, self._end_frame = frames, self._to_frame(end)
            self._loop_seconds = self._loop = None
            self._channels = {m.channel for m in messages if hasattr(m, 'channel')}
            self._loaded = True
        self._live_programs = {}
        self._move_to(0)

    def play(self, count_in: Sequence[tuple[float, bool]] = ()) -> None:
        if not self._loaded or self._running:
            return
        if not self._ensure_stream():
            return
        if self._stale:
            self._move_to(self._pos)
        else:
            # Resuming where we paused: the synth is as the song left it apart from
            # the pedals. Don't chase here -- replaying a reset sysex would cut
            # held live notes.
            for (ch, ctrl), value in self._lifted_pedals.items():
                self._ffi.fn['cc'](self._synth, ch, ctrl, value)
        self._lifted_pedals = {}
        if count_in:
            self._start_count_in(count_in)
        self._resume()

    def pause(self) -> None:
        if not self._running:
            return
        # Holds at _pos, the end of the last rendered block: everything before it
        # has already been handed to the device.
        self._halt()
        if self._lead_to is not None and self._pos < self._lead_to:
            self._pos = self._lead_to   # the cursor is still there
        self._clear_count_in()
        self._release_notes()

    def stop(self) -> None:
        '''Back to a stopped state at 0. Notes are released, not cut, so a song's
        final chord rings out; the synth reset waits for the next play().
        '''
        self._halt()
        self._release_notes()
        self._set_position(0)
        self._stale = True

    def seek(self, seconds: float) -> None:
        was_running = self._running
        self._halt()
        self._move_to(self._to_frame(max(0.0, seconds)))
        if was_running:
            self._resume()

    def _halt(self) -> None:
        with self._lock:
            self._running = False

    def _resume(self) -> None:
        with self._lock:
            self._restart_clock()
            self._running = True

    def _restart_clock(self) -> None:
        self._unwrapped = self._pos
        self._clock = _Clock(self._pos / self.sample_rate, self._scale)

    def _to_frame(self, seconds: float, scale: float | None = None) -> int:
        return to_frame(seconds, self.sample_rate, scale or self._scale)

    def _start_count_in(self, count_in: Sequence[tuple[float, bool]]) -> None:
        '''Only valid while halted.'''
        start = self._pos
        self._clicks = sorted((start - self._to_frame(s), accent) for s, accent in count_in)
        self._lead_to = start
        self._pos = self._clicks[0][0]

    def _clear_count_in(self) -> None:
        self._lead_to, self._clicks = None, []

    # Practice timing. Both take effect mid-playback without a gap.

    # Whatever takes time is computed before taking the lock, which the audio
    # callback would otherwise wait for.

    def set_tempo_scale(self, scale: float) -> None:
        if scale == self._scale:
            return
        frames = [self._to_frame(t, scale) for t in self._seconds]
        loop, loop_cursor = self._loop_frames(self._loop_seconds, frames, scale)
        with self._lock:
            ratio, self._scale = self._scale / scale, scale
            self._frames, self._end_frame = frames, self._to_frame(self._end_seconds)
            self._loop, self._loop_cursor = loop, loop_cursor
            # _cursor stays: it's an index, so no event is repeated or skipped.
            self._pos = round(self._pos * ratio)
            if self._lead_to is not None:
                self._lead_to = round(self._lead_to * ratio)
                self._clicks = [(round(f * ratio), accent) for f, accent in self._clicks]
            if self._running:
                self._restart_clock()

    def set_loop(self, loop: tuple[float, float] | None) -> None:
        messages = []
        if loop is not None:
            first, last = (bisect.bisect_left(self._seconds, t) for t in loop)
            messages = loop_events(self._messages[:first], self._messages[first:last])
        frames, cursor = self._loop_frames(loop, self._frames, self._scale)
        with self._lock:
            self._loop_seconds, self._loop_messages = loop, messages
            self._loop, self._loop_cursor = frames, cursor

    def _loop_frames(self, loop: tuple[float, float] | None, event_frames: list[int],
                     scale: float) -> tuple[tuple[int, int] | None, int]:
        if loop is None:
            return None, 0
        start, end = (self._to_frame(t, scale) for t in loop)
        if end <= start:
            return None, 0
        return (start, end), bisect.bisect_left(event_frames, start)

    def _set_position(self, frame: int) -> None:
        with self._lock:
            self._pos = frame
            self._cursor = bisect.bisect_left(self._frames, frame)
            self._clear_count_in()

    def _move_to(self, frame: int) -> None:
        '''Jump to `frame` with the synth in the state it would have there.'''
        self._set_position(frame)
        self._lifted_pedals = {}
        self._ffi.fn['system_reset'](self._synth)
        self._restore_live_programs(self._ffi.fn)
        self._chase()
        self._stale = False

    def _chase(self) -> None:
        for msg in chase_events(self._messages[:self._cursor]):
            self._send(msg, self._ffi.fn)

    def _release_notes(self) -> None:
        value = ctypes.c_int()
        for ch in self._channels:
            for ctrl in _PEDALS:
                self._ffi.fn['get_cc'](self._synth, ch, ctrl, ctypes.byref(value))
                if value.value:
                    self._lifted_pedals[ch, ctrl] = value.value
                    self._ffi.fn['cc'](self._synth, ch, ctrl, 0)
            self._ffi.fn['notes_off'](self._synth, ch)
        if self.underruns > self._reported_underruns:
            print(f'[SequencerBackend] {self.underruns - self._reported_underruns} '
                  'audio dropout(s) detected')
            self._reported_underruns = self.underruns

    def _ensure_stream(self) -> bool:
        '''PortAudio stops the stream for good if its device disappears. Reopen
        on whatever is the default now, resampling if its native rate differs
        (the synth's rate is fixed at creation). False if nothing could be opened.
        '''
        if self._stream is not None and self._stream.active:
            return True
        print('[SequencerBackend] audio stream stopped, reopening')
        self._close_stream()
        try:
            devices.refresh()
            candidates = devices.default_output_devices()
        except Exception as e:
            print(f'[SequencerBackend] cannot list audio devices: {e}')
            return False
        for device in candidates:
            try:
                self._stream = devices.open_output_stream(
                    devices.at_rate(device, self.sample_rate), self._callback)
                self._stream.start()
            except Exception as e:
                print(f'[SequencerBackend] {device.host_api}: {e}')
                self._close_stream()
                continue
            self.device_name = f'{device.name} ({device.host_api})'
            return True
        return False

    # ------------------------------------------------------------------
    # Position / status
    # ------------------------------------------------------------------

    def get_clock_seconds(self) -> float:
        '''Song position from frames rendered. Blocks are rendered all at once and
        at slightly uneven intervals, so progress between them is interpolated --
        otherwise the display would visibly judder. It never gets more than
        _CLOCK_SLACK_S past what was actually rendered, so a stalled stream still
        stalls the clock, and it never runs backwards during playback.

        Like FluidPlayerBackend's clock, this leads what's heard by the output
        latency; get_heard_seconds() doesn't.
        '''
        clock = self._clock
        if not self._running:
            return self._pos / self.sample_rate * self._scale
        return clock.song_seconds(clock.now())

    def get_heard_seconds(self) -> float:
        clock, stream = self._clock, self._stream
        if not self._running:
            return self._pos / self.sample_rate * self._scale
        return clock.song_seconds(clock.now() - (stream.latency if stream else 0.0))

    def get_status(self) -> PlayerStatus:
        '''DONE once past the file's last event. The position keeps advancing
        until stop(), which recording past the end of a file relies on.
        '''
        if not self._running:
            return PlayerStatus.READY
        loop = self._loop
        if self._pos < self._end_frame or (loop is not None and self._pos < loop[1]):
            return PlayerStatus.PLAYING
        return PlayerStatus.DONE

    # ------------------------------------------------------------------
    # Muting + live passthrough
    # ------------------------------------------------------------------

    def set_channel_muted(self, channel: int, muted: bool) -> None:
        '''Drop the file's note-ons on `channel`. Live notes are unaffected.'''
        with self._lock:
            if muted:
                self._muted |= 1 << channel
            else:
                self._muted &= ~(1 << channel)
        if muted:
            self._ffi.fn['sounds_off'](self._synth, channel)

    def _live(self, name: str, *args) -> None:
        with self._live_lock:
            if self._synth:
                self._ffi.fn[name](self._synth, *args)

    def note_on(self, channel: int, note: int, velocity: int) -> None:
        self._live('noteon', channel, note, velocity)

    def note_off(self, channel: int, note: int) -> None:
        self._live('noteoff', channel, note)

    def cc(self, channel: int, ctrl: int, value: int) -> None:
        self._lifted_pedals.pop((channel, ctrl), None)   # don't undo this on play()
        self._live('cc', channel, ctrl, value)

    def program_change(self, channel: int, program: int) -> None:
        self._live_programs[channel] = program
        self._live('prog', channel, program)

    def all_notes_off(self, channel: int) -> None:
        self._live('notes_off', channel)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def _close_stream(self) -> None:
        if self._stream is not None:
            self._stream.close()   # waits for a running callback to finish
            self._stream = None
            self._last_callback = None

    def shutdown(self) -> None:
        self._halt()
        self._close_stream()   # before the synth its callback renders from
        with self._live_lock:
            synth, self._synth = self._synth, None
        settings, self._settings = self._settings, None
        if synth:
            self._ffi.fn['delete_fluid_synth'](synth)
        if settings:
            self._ffi.fn['delete_fluid_settings'](settings)
