'''Computer-keyboard piano input (Plan Part 3.6) -- one of several
InputSource producers feeding the same piano/drum-pad pipeline.

Distinct from the mouse-driven on-screen keyboard slot
(render/slots/keyboard.py, Milestone 3): that widget is wired directly to
App.kb_note_on/off for click-to-play. This is a genuine MIDI *input device*
in the Plan Part 3.6 sense -- physical key presses mapped to notes, feeding
the same note_on_callback/record_*_callback pipeline a real USB keyboard
would (and, like a real keyboard, participates in recording and in the
Shift-as-sustain-pedal semantics below).
'''
from __future__ import annotations

import pygame

from midivis.input.base import InputSource
from midivis.input.roles import ROLE_PIANO

# Computer keyboard -> MIDI note mapping (ported verbatim from the old
# repo's midi_input.py).
# Z row = white keys C4-B4 | A row = black keys C#4-A#4
# Q row = white keys C5-B5 | number row = black keys C#5-A#5
_KEY_NOTE = {
    pygame.K_z: 60, pygame.K_x: 62, pygame.K_c: 64, pygame.K_v: 65,   # C4 D4 E4 F4
    pygame.K_b: 67, pygame.K_n: 69, pygame.K_m: 71,                    # G4 A4 B4
    pygame.K_s: 61, pygame.K_d: 63, pygame.K_g: 66, pygame.K_h: 68, pygame.K_j: 70,
    pygame.K_q: 72, pygame.K_w: 74, pygame.K_e: 76, pygame.K_r: 77,   # C5 D5 E5 F5
    pygame.K_t: 79, pygame.K_y: 81, pygame.K_u: 83,                    # G5 A5 B5
    pygame.K_2: 73, pygame.K_3: 75, pygame.K_5: 78, pygame.K_6: 80, pygame.K_7: 82,
}


class ComputerKeyboardInput(InputSource):
    device_id = '__computer__'
    display_name = 'Computer Keyboard'

    def __init__(self) -> None:
        super().__init__()
        self.key_note_map: dict[int, int] = dict(_KEY_NOTE)
        self._held: dict[int, int] = {}

    def handle_event(self, event) -> bool:
        '''Handle a pygame KEYDOWN/KEYUP event. Returns True if consumed.'''
        if event.type == pygame.KEYDOWN:
            if event.key in (pygame.K_LSHIFT, pygame.K_RSHIFT):
                self.cc64_state[0] = True   # one pedal, whatever channel is recorded
                if self.record_cc_callback:
                    self.record_cc_callback(64, 127, self.record_channel)
                return False
            if self.muted or event.key in self._held:
                return False
            note = self.key_note_map.get(event.key)
            if note is not None:
                self._held[event.key] = note
                self.active_notes.add(note)
                if self.note_on_callback:
                    self.note_on_callback(ROLE_PIANO, note, 100)
                if self.record_note_on_callback:
                    self.record_note_on_callback(note, 100, self.record_channel)
                return True

        elif event.type == pygame.KEYUP:
            if event.key in (pygame.K_LSHIFT, pygame.K_RSHIFT):
                self.cc64_state[0] = False
                if self.record_cc_callback:
                    self.record_cc_callback(64, 0, self.record_channel)
                # Sustain pedal released -- release every note no longer
                # physically held (same "pedal" semantics as a real keyboard).
                still_held = set(self._held.values())
                for note in list(self.active_notes):
                    if note not in still_held:
                        self.active_notes.discard(note)
                        if self.note_off_callback:
                            self.note_off_callback(ROLE_PIANO, note)
                return False   # don't consume -- other handlers may need shift-up too

            note = self._held.pop(event.key, None)
            if note is not None:
                # Recorded at key-up even with the pedal down: the take also has the
                # pedal's CC64, which is what sustains the note on playback.
                self._record_note_off(note)
                pedal = bool(pygame.key.get_mods() & pygame.KMOD_SHIFT)
                if not pedal:
                    self.active_notes.discard(note)
                    if self.note_off_callback:
                        self.note_off_callback(ROLE_PIANO, note)
                return True

        return False

    def release_all(self) -> None:
        for note in self._held.values():
            self._record_note_off(note)
        for note in list(self.active_notes):
            if self.note_off_callback:
                self.note_off_callback(ROLE_PIANO, note)
        self.active_notes.clear()
        self._held.clear()
