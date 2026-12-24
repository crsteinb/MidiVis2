'''On-screen drum pad input (Plan Part 3.6).

A grid of clickable pads is *also* just another producer into the same
drum_pads pipeline a hardware pad controller feeds (via RtMidiInput's
per-channel `drum_pads` role) -- not a separate, parallel feature. Default
layout pre-populates from the standard GM percussion kit
(midi.instruments.GM_DRUM_NOTE_NAMES); each pad's source note is remappable
and persisted in settings['midi_inputs']['__drum_pads__']['pad_notes'].
'''
from __future__ import annotations

from midivis.input.base import InputSource
from midivis.input.roles import ROLE_DRUM_PADS
from midivis.midi.instruments import GM_DRUM_NOTE_NAMES

# 16 pads in a sensible playing layout (kick/snare/hats first), not raw
# note-number order.
DEFAULT_PAD_NOTES: list[int] = [
    36, 38, 42, 46, 41, 45, 48, 51,
    49, 57, 39, 54, 56, 37, 60, 62,
]


class DrumPadInput(InputSource):
    device_id = '__drum_pads__'
    display_name = 'On-Screen Drum Pads'

    def __init__(self, pad_notes: list[int] | None = None) -> None:
        super().__init__()
        self.pad_notes: list[int] = list(pad_notes) if pad_notes else list(DEFAULT_PAD_NOTES)

    def pad_label(self, pad_index: int) -> str:
        note = self.pad_notes[pad_index]
        return GM_DRUM_NOTE_NAMES.get(note, f'Note {note}')

    def set_pad_note(self, pad_index: int, note: int) -> None:
        self.pad_notes[pad_index] = note

    def pad_on(self, pad_index: int, velocity: int = 100) -> None:
        if not (0 <= pad_index < len(self.pad_notes)):
            return
        note = self.pad_notes[pad_index]
        self.active_notes.add(note)
        if self.note_on_callback:
            self.note_on_callback(ROLE_DRUM_PADS, note)
        if self.record_note_on_callback:
            self.record_note_on_callback(note, velocity, self.record_channel)

    def pad_off(self, pad_index: int) -> None:
        if not (0 <= pad_index < len(self.pad_notes)):
            return
        note = self.pad_notes[pad_index]
        self.active_notes.discard(note)
        if self.note_off_callback:
            self.note_off_callback(ROLE_DRUM_PADS, note)
        if self.record_note_off_callback:
            self.record_note_off_callback(note, 0, self.record_channel)

    def release_all(self) -> None:
        for pad_index in range(len(self.pad_notes)):
            note = self.pad_notes[pad_index]
            if note in self.active_notes and self.note_off_callback:
                self.note_off_callback(ROLE_DRUM_PADS, note)
        self.active_notes.clear()
