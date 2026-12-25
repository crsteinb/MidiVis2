'''Hardware USB MIDI input (Plan Part 3.6/3.7).

Per-channel role routing (`piano` / `drum_pads` / `ignore`, input/roles.py)
replaces the old repo's `ChannelAction` model, which declared but never
implemented `volume`/`tempo`/`pitch_bend`/`cc` action kinds -- Plan Part
3.7's "no more half-built dead branches". A single physical device (an
Akai-style combo controller) can have channel 1 routed to `piano` and
channel 10 to `drum_pads` simultaneously; two separate devices typically
have all their channels routed to one role each.

Also implements Plan Part 3.7's CC64 live-passthrough fix: previously a
hardware sustain pedal was only ever recorded (via `record_cc_callback`),
never forwarded to the audio engine for *live* preview notes, so pressing a
real pedal while playing along had no audible effect -- unlike the
computer-keyboard path, where Shift acts as an (emulated) sustain via note
latching. `cc_callback` closes that gap by forwarding CC64 straight to
`AudioEngine.cc()`, letting FluidSynth's own built-in sustain handling
engage for real.

rtmidi's callback fires on a library-owned thread, not the caller's --
everything here is either simple set/dict mutation or invoking callbacks the
rest of the app already expects to be called from an arbitrary thread (the
on-screen keyboard's note_on/off already go straight into ctypes calls into
FluidSynth from the main/UI thread; nothing here is more delicate than that).
'''
from __future__ import annotations

from midivis.input.base import InputSource
from midivis.input.roles import ROLE_DRUM_PADS, ROLE_IGNORE, ROLE_PIANO


class RtMidiInput(InputSource):
    def __init__(self, port_name: str) -> None:
        super().__init__()
        self.port_name = port_name
        self.device_id = port_name
        self.display_name = port_name
        # {channel: role} -- every channel defaults to piano, so a plain
        # keyboard "just works" with no per-channel setup needed.
        self.channel_roles: dict[int, str] = {ch: ROLE_PIANO for ch in range(16)}
        # Notes currently held: (channel, note) -> the role it was opened under, or
        # None if it was only recorded (device muted).
        self._note_roles: dict[tuple[int, int], str | None] = {}
        self._midi_in = None

    def start(self) -> bool:
        '''False if the port couldn't be opened, e.g. another program has it.'''
        midi_in = None
        try:
            import rtmidi
            midi_in = rtmidi.MidiIn()
            ports = midi_in.get_ports()
            if self.port_name not in ports:
                print(f'[RtMidiInput] Port not found: {self.port_name}')
                return False
            idx = ports.index(self.port_name)
            midi_in.open_port(idx)
            midi_in.set_callback(self._callback)
            self._midi_in = midi_in
            print(f'[RtMidiInput] Connected: {self.port_name}')
            return True
        except Exception as e:
            print(f'[RtMidiInput] Failed to open {self.port_name}: {e}')
            return False

    def stop(self) -> None:
        self.release_all()
        if self._midi_in:
            try:
                self._midi_in.close_port()
            except Exception:
                pass
            self._midi_in = None
            print(f'[RtMidiInput] Disconnected: {self.port_name}')

    def release_all(self) -> None:
        for (_, note), role in list(self._note_roles.items()):
            if role is not None and self.note_off_callback:
                self.note_off_callback(role, note)
            self._record_note_off(note)
        self.active_notes.clear()
        self._note_roles.clear()

    def _callback(self, message, data) -> None:
        msg_bytes, _ = message
        if len(msg_bytes) < 2:
            return
        status = msg_bytes[0]
        msg_type = (status >> 4) & 0xF
        channel = status & 0xF
        role = self.channel_roles.get(channel, ROLE_PIANO)

        if role == ROLE_IGNORE:
            return

        if msg_type == 0xB and len(msg_bytes) >= 3:   # control_change
            control, value = msg_bytes[1], msg_bytes[2]
            if control == 64:
                self.cc64_state[channel] = (value >= 64)
                if self.cc_callback and not self.muted and role == ROLE_PIANO:
                    self.cc_callback(channel, 64, value)
            if self.record_cc_callback:
                self.record_cc_callback(control, value, self.record_channel)
            return

        if msg_type == 0x9 and len(msg_bytes) >= 3:   # note_on
            note, velocity = msg_bytes[1], msg_bytes[2]
            if velocity > 0:
                self._note_roles[channel, note] = None if self.muted else role
                if not self.muted:
                    self.active_notes.add(note)
                    if self.note_on_callback:
                        self.note_on_callback(role, note, velocity)
                if self.record_note_on_callback:
                    self.record_note_on_callback(note, velocity, self.record_channel)
            else:
                self._note_off(channel, note, 0)

        elif msg_type == 0x8 and len(msg_bytes) >= 3:  # note_off
            note, velocity = msg_bytes[1], msg_bytes[2]
            self._note_off(channel, note, velocity)

    def _note_off(self, channel: int, note: int, velocity: int) -> None:
        opened_role = self._note_roles.pop((channel, note), None)
        self.active_notes.discard(note)
        if opened_role is not None and self.note_off_callback:
            self.note_off_callback(opened_role, note)
        if self.record_note_off_callback:
            self.record_note_off_callback(note, velocity, self.record_channel)

    def to_dict(self) -> dict:
        return {'muted': self.muted,
                'channel_roles': {str(ch): r for ch, r in self.channel_roles.items()}}

    def load_dict(self, d: dict) -> None:
        self.muted = d.get('muted', False)
        if 'channel_roles' in d:
            self.channel_roles = {int(ch): r for ch, r in d['channel_roles'].items()}
