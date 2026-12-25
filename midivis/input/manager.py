'''Owns every MIDI input source (Plan Part 3.6): the computer keyboard, all
currently-connected USB MIDI ports, and the on-screen drum pad grid. Routes
each source's role-tagged note events (input/roles.py) to the right sink --
`piano_note_on/off` or `drum_note_on/off`, both supplied by the caller (App)
-- and forwards recording/live-CC callbacks to every current *and future*
source uniformly, so a device that connects mid-recording still gets
captured correctly.

Device detection polls a PersistentPortEnumerator's cached reading (refreshed
on its own schedule inside a persistent child process, device_enum.py)
rather than spawning a subprocess per poll -- decoupling the two also lets
this loop check more often (cheap: a lock + set copy) than the enumerator
itself needs to re-scan hardware.
'''
from __future__ import annotations

import threading
import time
from typing import Callable

from midivis.input.base import InputSource
from midivis.input.device_enum import PersistentPortEnumerator
from midivis.input.drum_pads import DrumPadInput
from midivis.input.keyboard_input import ComputerKeyboardInput
from midivis.input.roles import ROLE_DRUM_PADS, ROLE_PIANO
from midivis.input.rtmidi_input import RtMidiInput

# Consecutive missed polls before a port already connected is torn down --
# guards against a transient enumeration miss being mistaken for a real
# disconnect (ported from the old repo's equivalent debounce).
_MISSING_POLLS_BEFORE_DISCONNECT = 2
_DETECT_POLL_INTERVAL_S = 1.0
# How long to leave a port alone after failing to open it.
_OPEN_RETRY_S = 5.0


class InputManager:
    def __init__(self, piano_note_on: Callable[[int, int], None], piano_note_off: Callable[[int], None],
                 drum_note_on: Callable[[int, int], None], drum_note_off: Callable[[int], None],
                 cc_callback: Callable[[int, int, int], None] | None = None) -> None:
        self._piano_note_on = piano_note_on
        self._piano_note_off = piano_note_off
        self._drum_note_on = drum_note_on
        self._drum_note_off = drum_note_off
        self._cc_callback = cc_callback

        self._lock = threading.Lock()
        self._rtmidi_inputs: dict[str, RtMidiInput] = {}
        self._saved_device_settings: dict[str, dict] = {}
        self._enumerator = PersistentPortEnumerator()
        self._detect_thread: threading.Thread | None = None
        self._running = False

        self._record_note_on_cb: Callable | None = None
        self._record_note_off_cb: Callable | None = None
        self._record_cc_cb: Callable | None = None
        self._record_channel = 0

        self.computer_keyboard = ComputerKeyboardInput()
        self._wire(self.computer_keyboard)
        self.drum_pads = DrumPadInput()
        self._wire(self.drum_pads)

    def _wire(self, source: InputSource) -> None:
        source.note_on_callback = self._dispatch_note_on
        source.note_off_callback = self._dispatch_note_off
        source.cc_callback = self._cc_callback
        source.record_note_on_callback = self._record_note_on_cb
        source.record_note_off_callback = self._record_note_off_cb
        source.record_cc_callback = self._record_cc_cb
        source.record_channel = self._record_channel

    def _dispatch_note_on(self, role: str, note: int, velocity: int) -> None:
        if role == ROLE_PIANO:
            self._piano_note_on(note, velocity)
        elif role == ROLE_DRUM_PADS:
            self._drum_note_on(note, velocity)

    def _dispatch_note_off(self, role: str, note: int) -> None:
        if role == ROLE_PIANO:
            self._piano_note_off(note)
        elif role == ROLE_DRUM_PADS:
            self._drum_note_off(note)

    # ── Lifecycle ────────────────────────────────────────────────────────

    def start(self) -> None:
        self._running = True
        self._enumerator.start()
        self._detect_thread = threading.Thread(
            target=self._detect_loop, daemon=True, name='midi-detect')
        self._detect_thread.start()

    def stop(self) -> None:
        self._running = False
        self._enumerator.stop()
        self.computer_keyboard.release_all()
        self.drum_pads.release_all()
        with self._lock:
            inputs = list(self._rtmidi_inputs.values())
        for inp in inputs:
            inp.stop()

    # ── Record callbacks ─────────────────────────────────────────────────

    def set_record_callbacks(self, note_on_cb: Callable | None, note_off_cb: Callable | None,
                              cc_cb: Callable | None = None, record_channel: int = 0) -> None:
        '''Attach (or detach with None) record callbacks on every current and
        future input. `record_channel` is propagated to every source so it
        records on the arm-panel's chosen channel regardless of whatever
        channel it happens to be sending/receiving live.
        '''
        self._record_note_on_cb = note_on_cb
        self._record_note_off_cb = note_off_cb
        self._record_cc_cb = cc_cb
        self._record_channel = record_channel
        for inp in self._all_sources():
            inp.record_note_on_callback = note_on_cb
            inp.record_note_off_callback = note_off_cb
            inp.record_cc_callback = cc_cb
            inp.record_channel = record_channel

    def get_cc64_state(self) -> dict[int, bool]:
        '''{channel: True} for any channel where CC#64 is currently held,
        across every input -- used to seed a freshly-armed recording.
        '''
        result: dict[int, bool] = {}
        for inp in self._all_sources():
            for ch, held in inp.cc64_state.items():
                if held:
                    result[ch] = True
        return result

    # ── Event routing ────────────────────────────────────────────────────

    def handle_event(self, event) -> bool:
        return self.computer_keyboard.handle_event(event)

    # ── Aggregated state ─────────────────────────────────────────────────

    def _all_sources(self) -> list[InputSource]:
        with self._lock:
            rtmidi_inputs = list(self._rtmidi_inputs.values())
        return [self.computer_keyboard, self.drum_pads] + rtmidi_inputs

    @property
    def inputs(self) -> list[InputSource]:
        '''All input sources, for the properties panel's MIDI-input list.'''
        return self._all_sources()

    def set_muted(self, device_id: str, muted: bool) -> None:
        for inp in self._all_sources():
            if inp.device_id == device_id:
                inp.muted = muted
                if muted:
                    inp.release_all()
                return

    # ── Device detection ─────────────────────────────────────────────────

    def _detect_loop(self) -> None:
        missing_counts: dict[str, int] = {}
        retry_at: dict[str, float] = {}
        while self._running:
            try:
                current_ports = self._enumerator.get_ports()
                with self._lock:
                    known_ports = set(self._rtmidi_inputs.keys())

                for port in current_ports - known_ports:
                    if time.monotonic() < retry_at.get(port, 0.0):
                        continue
                    inp = RtMidiInput(port)
                    self._wire(inp)
                    saved = self._saved_device_settings.get(port)
                    if saved:
                        inp.load_dict(saved)
                    if not inp.start():
                        retry_at[port] = time.monotonic() + _OPEN_RETRY_S
                        continue
                    retry_at.pop(port, None)
                    # Again, in case a recording started or stopped meanwhile.
                    self._wire(inp)
                    with self._lock:
                        self._rtmidi_inputs[port] = inp

                for port in current_ports:
                    missing_counts.pop(port, None)

                with self._lock:
                    still_connected = set(self._rtmidi_inputs.keys())
                for port in still_connected - current_ports:
                    missing_counts[port] = missing_counts.get(port, 0) + 1
                    if missing_counts[port] >= _MISSING_POLLS_BEFORE_DISCONNECT:
                        with self._lock:
                            inp = self._rtmidi_inputs.pop(port, None)
                        if inp:
                            self._saved_device_settings[port] = inp.to_dict()
                            inp.stop()
                        missing_counts.pop(port, None)
            except Exception as e:
                print(f'[InputManager] Detect error: {e}')

            time.sleep(_DETECT_POLL_INTERVAL_S)

    # ── Settings ─────────────────────────────────────────────────────────

    def load_settings(self, settings: dict) -> None:
        midi_cfg = settings.get('midi_inputs', {})
        # Kept for the detect loop to apply to devices as they connect.
        self._saved_device_settings = {
            k: v for k, v in midi_cfg.items() if k not in ('__computer__', '__drum_pads__')}

        ck_cfg = midi_cfg.get('__computer__', {})
        self.computer_keyboard.muted = ck_cfg.get('muted', False)
        if 'key_note_map' in ck_cfg:
            try:
                self.computer_keyboard.key_note_map = {
                    int(k): int(v) for k, v in ck_cfg['key_note_map'].items()}
            except (AttributeError, TypeError, ValueError) as e:
                print(f'[InputManager] Ignoring invalid key_note_map in settings: {e}')

        dp_cfg = midi_cfg.get('__drum_pads__', {})
        self.drum_pads.muted = dp_cfg.get('muted', False)
        if 'pad_notes' in dp_cfg:
            self.drum_pads.pad_notes = list(dp_cfg['pad_notes'])

    def save_settings(self, settings: dict) -> None:
        # Devices that aren't plugged in right now keep what was saved for them.
        midi_cfg: dict = {
            **self._saved_device_settings,
            '__computer__': {
                'muted': self.computer_keyboard.muted,
                'key_note_map': {str(k): v for k, v in self.computer_keyboard.key_note_map.items()},
            },
            '__drum_pads__': {
                'muted': self.drum_pads.muted,
                'pad_notes': list(self.drum_pads.pad_notes),
            },
        }
        with self._lock:
            for port, inp in self._rtmidi_inputs.items():
                midi_cfg[port] = inp.to_dict()
        settings['midi_inputs'] = midi_cfg
