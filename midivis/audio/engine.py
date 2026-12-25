'''AudioEngine: the interface both playback backends implement (Plan Part 3.1).

FluidPlayerBackend (fluid_player.py) drives FluidSynth's own player;
SequencerBackend (sequencer.py) is our own sample-accurate engine. factory.py picks
one from the "audio.backend" setting; the rest of the app doesn't know which.

get_clock_seconds() is the *authoritative* elapsed-time source. This is a deliberate
change from the old MidiVis, where App owned a wall-clock timer
(App._t0_ticks/pygame.time.get_ticks()) independent of the engine. Moving clock
ownership into the engine means each backend can be honest about where its clock
actually comes from — FluidPlayerBackend's is still wall-clock (documented, not a
hidden gotcha; see fluid_player.py), while SequencerBackend's is
samples-rendered/sample-rate, a true audio-derived clock.
'''
from __future__ import annotations

from collections.abc import Sequence
from enum import Enum
from typing import Protocol, runtime_checkable

from midivis.midi.model import TempoMap


class PlayerStatus(Enum):
    READY = 0
    PLAYING = 1
    STOPPING = 2
    DONE = 3


@runtime_checkable
class AudioEngine(Protocol):
    backend_id: str   # the "audio.backend" setting value that selects this engine
    # Whether set_tempo_scale(), set_loop() and play()'s count_in do anything. If
    # not, the app loops by seeking and does without the other two.
    practice_timing: bool

    def load(self, midi_bytes: bytes, tempo_map: TempoMap) -> None:
        '''Load a MIDI file (already-serialized bytes) for playback.'''
        ...

    def play(self, count_in: Sequence[tuple[float, bool]] = ()) -> None:
        '''Resume/start playback from the current position. `count_in` is clicks to
        play first, as (song seconds before that position, accented); meanwhile the
        clock runs up to the position from before it, possibly from below 0.
        '''
        ...

    def pause(self) -> None:
        '''Stop playback, holding the current position.'''
        ...

    def stop(self) -> None:
        '''Reset to a stopped state at position 0.'''
        ...

    def seek(self, seconds: float) -> None:
        '''Jump to an absolute position, in seconds.'''
        ...

    def get_clock_seconds(self) -> float:
        '''Authoritative elapsed time, in seconds. Song time: at half tempo it
        advances half a second per second, and it jumps back when a loop repeats.
        '''
        ...

    def get_heard_seconds(self) -> float:
        '''The position coming out of the speakers right now, which trails
        get_clock_seconds() by the output latency.
        '''
        ...

    def set_tempo_scale(self, scale: float) -> None:
        '''0.5 = half speed. Kept across load().'''
        ...

    def set_loop(self, loop: tuple[float, float] | None) -> None:
        '''On reaching the second position, jump to the first. Cleared by load().'''
        ...

    def get_status(self) -> PlayerStatus:
        ...

    def set_channel_muted(self, channel: int, muted: bool) -> None:
        ...

    def note_on(self, channel: int, note: int, velocity: int) -> None:
        '''Live/preview note-on — bypasses the player and any channel muting.'''
        ...

    def note_off(self, channel: int, note: int) -> None:
        ...

    def cc(self, channel: int, ctrl: int, value: int) -> None:
        ...

    def program_change(self, channel: int, program: int) -> None:
        ...

    def all_notes_off(self, channel: int) -> None:
        ...

    def shutdown(self) -> None:
        ...
