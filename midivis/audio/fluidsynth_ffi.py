'''Shared ctypes bindings to libfluidsynth.

Extracted from the old MidiVis's fluid_engine.py (the FluidEngine class hand-rolled
its own bindings inline) so both FluidPlayerBackend and SequencerBackend (which
renders via fluid_synth_write_float directly instead of using fluid_player) sit on
one binding layer rather than each duplicating ctypes signatures independently.

Platform differences (library name, DLL search path, driver names) are confined to
this file (Plan Part 3.8). Only Windows has actually been run.
'''
from __future__ import annotations

import ctypes
import os
import sys
from ctypes import c_char_p, c_double, c_int, c_size_t, c_void_p
from dataclasses import dataclass

FLUID_PLAYER_READY = 0
FLUID_PLAYER_PLAYING = 1
FLUID_PLAYER_STOPPING = 2
FLUID_PLAYER_DONE = 3

MIDI_NOTE_ON = 0x90

# fluid_player playback callback signature: int (*)(void *data, fluid_midi_event_t *event)
MIDI_CALLBACK_TYPE = ctypes.CFUNCTYPE(c_int, c_void_p, c_void_p)

if sys.platform == 'win32':
    LIB_NAME = 'libfluidsynth-3.dll'
    DRIVERS = ('wasapi', 'dsound', 'waveout')
elif sys.platform == 'darwin':
    LIB_NAME = 'libfluidsynth.3.dylib'
    DRIVERS = ('coreaudio',)
else:
    LIB_NAME = 'libfluidsynth.so.3'
    DRIVERS = ('pipewire', 'pulseaudio', 'alsa')

# fluid_log level FLUID_WARN — driver-probe diagnostics like "SDL3 not initialized".
# FLUID_ERR/FLUID_PANIC are unaffected by suppressing this level.
_FLUID_WARN = 2


def _bind(lib) -> dict:
    def fn(name, argtypes, restype):
        f = getattr(lib, name)
        f.argtypes = argtypes
        f.restype = restype
        return f

    return {
        # settings
        'new_fluid_settings':    fn('new_fluid_settings',    [],                               c_void_p),
        'delete_fluid_settings': fn('delete_fluid_settings', [c_void_p],                       None),
        'setstr':                fn('fluid_settings_setstr',  [c_void_p, c_char_p, c_char_p],  c_int),
        'setint':                fn('fluid_settings_setint',  [c_void_p, c_char_p, c_int],     c_int),
        'setnum':                fn('fluid_settings_setnum',  [c_void_p, c_char_p, c_double],  c_int),
        # synth
        'new_fluid_synth':       fn('new_fluid_synth',        [c_void_p],                      c_void_p),
        'delete_fluid_synth':    fn('delete_fluid_synth',     [c_void_p],                      None),
        'sfload':                fn('fluid_synth_sfload',     [c_void_p, c_char_p, c_int],     c_int),
        'noteon':                fn('fluid_synth_noteon',     [c_void_p, c_int, c_int, c_int], c_int),
        'noteoff':               fn('fluid_synth_noteoff',    [c_void_p, c_int, c_int],        c_int),
        'cc':                    fn('fluid_synth_cc',         [c_void_p, c_int, c_int, c_int], c_int),
        'get_cc':                fn('fluid_synth_get_cc',     [c_void_p, c_int, c_int, c_void_p], c_int),
        'prog':                  fn('fluid_synth_program_change', [c_void_p, c_int, c_int],    c_int),
        'notes_off':             fn('fluid_synth_all_notes_off',  [c_void_p, c_int],           c_int),
        'sounds_off':            fn('fluid_synth_all_sounds_off', [c_void_p, c_int],           c_int),
        'system_reset':          fn('fluid_synth_system_reset',   [c_void_p],                  c_int),
        'pitch_bend':            fn('fluid_synth_pitch_bend',     [c_void_p, c_int, c_int],    c_int),
        'channel_pressure':      fn('fluid_synth_channel_pressure', [c_void_p, c_int, c_int],  c_int),
        'key_pressure':          fn('fluid_synth_key_pressure', [c_void_p, c_int, c_int, c_int], c_int),
        'sysex':                 fn('fluid_synth_sysex',
                                    [c_void_p, c_char_p, c_int, c_void_p, c_void_p, c_void_p, c_int], c_int),
        # (synth, frames, left buf, left offset, left stride, right buf, offset, stride)
        'write_float':           fn('fluid_synth_write_float',
                                    [c_void_p, c_int, c_void_p, c_int, c_int,
                                     c_void_p, c_int, c_int], c_int),
        # playback callback helpers
        'event_get_type':    fn('fluid_midi_event_get_type',    [c_void_p],            c_int),
        'event_get_channel': fn('fluid_midi_event_get_channel', [c_void_p],            c_int),
        'handle_event':      fn('fluid_synth_handle_midi_event', [c_void_p, c_void_p], c_int),
        # audio driver
        'new_fluid_audio_driver':    fn('new_fluid_audio_driver',    [c_void_p, c_void_p], c_void_p),
        'delete_fluid_audio_driver': fn('delete_fluid_audio_driver', [c_void_p],           None),
        # player
        'new_fluid_player':    fn('new_fluid_player',    [c_void_p],            c_void_p),
        'delete_fluid_player': fn('delete_fluid_player', [c_void_p],            None),
        'player_add':          fn('fluid_player_add',    [c_void_p, c_char_p],  c_int),
        'player_play':         fn('fluid_player_play',   [c_void_p],            c_int),
        'player_stop':         fn('fluid_player_stop',   [c_void_p],            c_int),
        'player_seek':         fn('fluid_player_seek',   [c_void_p, c_int],     c_int),
        'player_set_loop':     fn('fluid_player_set_loop',          [c_void_p, c_int],     c_int),
        'player_add_mem':      fn('fluid_player_add_mem',
                                  [c_void_p, c_char_p, c_size_t],               c_int),
        'player_set_cb':       fn('fluid_player_set_playback_callback',
                                  [c_void_p, MIDI_CALLBACK_TYPE, c_void_p],     c_int),
        'player_get_status':   fn('fluid_player_get_status',        [c_void_p],            c_int),
        'player_get_tick':     fn('fluid_player_get_current_tick',  [c_void_p],            c_int),
        'player_get_total':    fn('fluid_player_get_total_ticks',   [c_void_p],            c_int),
    }


@dataclass
class FluidSynthFFI:
    '''Bound libfluidsynth function tables. `fn` releases the GIL around each
    call; `rt` holds it, and is only for SequencerBackend's audio callback (see
    the threading notes in sequencer.py for why, and why nothing else may).
    '''
    fn: dict
    rt: dict


def load(bin_dir: str) -> FluidSynthFFI:
    '''Load the FluidSynth library from bin_dir and bind the function table.'''
    if hasattr(os, 'add_dll_directory'):  # Windows-only: DLL dependency resolution
        os.add_dll_directory(bin_dir)
    path = os.path.join(bin_dir, LIB_NAME)
    lib = ctypes.CDLL(path)

    # NULL disables the level. Must not be a Python no-op function: FluidSynth can
    # log while holding its synth mutex, and a Python callback would then wait for
    # the GIL -- which SequencerBackend's audio callback holds while waiting for
    # that same mutex.
    lib.fluid_set_log_function.argtypes = [c_int, c_void_p, c_void_p]
    lib.fluid_set_log_function.restype = c_void_p
    lib.fluid_set_log_function(_FLUID_WARN, None, None)

    return FluidSynthFFI(fn=_bind(lib), rt=_bind(ctypes.PyDLL(path)))


def create_synth(ffi: FluidSynthFFI, soundfont: str, sample_rate: float,
                 settings_int: dict[bytes, int] | None = None):
    '''Create (settings, synth) with `soundfont` loaded, cleaning up on failure.'''
    f = ffi.fn
    settings = f['new_fluid_settings']()
    if not settings:
        raise RuntimeError('fluid_settings creation failed')
    f['setnum'](settings, b'synth.sample-rate', float(sample_rate))
    for key, value in (settings_int or {}).items():
        f['setint'](settings, key, value)
    synth = f['new_fluid_synth'](settings)
    if not synth:
        f['delete_fluid_settings'](settings)
        raise RuntimeError('fluid_synth creation failed')
    if f['sfload'](synth, soundfont.encode(), 1) == -1:
        f['delete_fluid_synth'](synth)
        f['delete_fluid_settings'](settings)
        raise RuntimeError(f'sfload failed: {soundfont}')
    return settings, synth


def create_audio_driver(ffi: FluidSynthFFI, settings, synth,
                         drivers: tuple[str, ...] = DRIVERS):
    '''Try each driver name in order, returning (driver_handle, driver_name) for the
    first one that initializes.

    WASAPI first: lower latency and avoids DirectSound's documented corruption
    history (the old MidiVis hard-coded dsound only — see Plan Part 2's "DirectSound
    occasionally corrupts, needs a reboot" pitfall, and CLAUDE.md's "DirectSound
    corruption" known issue). Falls back to dsound, then waveout, so a machine
    without WASAPI support still works.
    '''
    for name in drivers:
        ffi.fn['setstr'](settings, b'audio.driver', name.encode())
        driver = ffi.fn['new_fluid_audio_driver'](settings, synth)
        if driver:
            return driver, name
    raise RuntimeError(f'no audio driver initialized (tried: {", ".join(drivers)})')
