'''Shared base for every MIDI input source (Plan Part 3.6).

The computer keyboard, each connected USB MIDI port, and the on-screen drum
pad grid all funnel into this same shape so InputManager/App never need to
special-case which kind of source produced an event:

- `note_on_callback(role, note, velocity)`/`note_off_callback(role, note)`: `role` is
  one of input.roles' constants -- so a single physical device (a combo
  keys+pads controller) can feed both the piano pipeline and the drum-pad
  pipeline from different channels without InputManager needing two
  different callback shapes.
- `record_*_callback`s fire regardless of `muted`, so a monitor-muted
  device can still be recorded.
- `cc_callback` is the live sustain-pedal (CC64) passthrough straight to the
  audio engine -- hardware pedal parity with the computer-keyboard path
  (Plan Part 3.7).
- `cc64_state` is tracked continuously (not just while recording) so a
  freshly-armed recording can seed its buffer with whichever pedals are
  already held down at arm time.
'''
from __future__ import annotations

from typing import Callable


class InputSource:
    device_id: str = ''
    display_name: str = ''

    def __init__(self) -> None:
        self.muted: bool = False
        self.active_notes: set[int] = set()
        self.note_on_callback: Callable[[str, int, int], None] | None = None
        self.note_off_callback: Callable[[str, int], None] | None = None
        self.record_note_on_callback: Callable[[int, int, int], None] | None = None
        self.record_note_off_callback: Callable[[int, int, int], None] | None = None
        self.record_cc_callback: Callable[[int, int, int], None] | None = None
        self.cc_callback: Callable[[int, int, int], None] | None = None
        self.cc64_state: dict[int, bool] = {}
        self.record_channel: int = 0

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def release_all(self) -> None:
        '''Let go of everything held, for the recording too: a source that is
        muted or unplugged mid-note won't send the note-off itself.
        '''
        raise NotImplementedError

    def _record_note_off(self, note: int) -> None:
        if self.record_note_off_callback:
            self.record_note_off_callback(note, 0, self.record_channel)
