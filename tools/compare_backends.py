'''Side-by-side check of the two audio backends' musical output (Milestone 6).

    python tools/compare_backends.py [file.mid ...]     (default: all of midiTracks/)

Renders each file offline (no audio device, faster than real time) once through
FluidSynth's fluid_player and once through SequencerBackend, then compares the
result. Reports, per file:
  level   RMS ratio, sequencer vs player, in dB (0 = equally loud)
  notes   note-ons sent to the synth: player / sequencer (should be equal)
  onset   sequencer note-on time minus player's, in ms: mean and largest
  drift   mean onset difference in the last quarter minus the first, in ms

Files are processed in parallel, a few at a time.

Needs numpy (a development-only dependency) and the FluidSynth/SoundFont paths
from the app's settings.
'''
from __future__ import annotations

import ctypes
import glob
import os
import sys
from concurrent.futures import ProcessPoolExecutor

import mido
import numpy as np

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
sys.path.insert(0, ROOT)

from midivis import settings  # noqa: E402
from midivis.audio import fluidsynth_ffi as ffi_mod  # noqa: E402
from midivis.audio.sequencer import SequencerBackend  # noqa: E402
from midivis.midi import channel_remap  # noqa: E402
from midivis.midi.model import TempoMap  # noqa: E402

RATE = 48000
# Allowed before a file is reported as FAIL (and the exit status is 1).
MAX_LEVEL_DB = 0.5
MAX_ONSET_MS = 4.0
MAX_DRIFT_MS = 1.0

BLOCK = 64   # FluidSynth's internal block, i.e. the finest timing it has
WORKERS = 4


def render_player(ffi, bin_dir, soundfont, data, frames):
    f = ffi.fn
    lib = ctypes.CDLL(os.path.join(bin_dir, ffi_mod.LIB_NAME))
    get_key, get_velocity = lib.fluid_midi_event_get_key, lib.fluid_midi_event_get_velocity
    get_key.argtypes = get_velocity.argtypes = [ctypes.c_void_p]
    onsets, rendered = [], 0

    @ffi_mod.MIDI_CALLBACK_TYPE
    def on_event(_, event):
        if f['event_get_type'](event) == ffi_mod.MIDI_NOTE_ON and get_velocity(event) > 0:
            onsets.append((f['event_get_channel'](event), get_key(event), rendered))
        return f['handle_event'](synth, event)

    config, synth = ffi_mod.create_synth(ffi, soundfont, RATE)
    player = f['new_fluid_player'](synth)
    f['player_add_mem'](player, data, len(data))
    f['player_set_cb'](player, on_event, None)
    f['player_play'](player)
    out = np.zeros((frames, 2), np.float32)
    for i in range(0, frames - BLOCK, BLOCK):
        rendered = i
        p = out[i:].ctypes.data
        f['write_float'](synth, BLOCK, p, 0, 2, p, 1, 2)
    f['delete_fluid_player'](player)
    f['delete_fluid_synth'](synth)
    f['delete_fluid_settings'](config)
    return out, onsets


def render_sequencer(ffi, soundfont, data, tempo_map, frames):
    config, synth = ffi_mod.create_synth(ffi, soundfont, RATE)
    engine = SequencerBackend(ffi, synth, RATE)
    engine._settings = config
    engine._ensure_stream = lambda: True   # no device: we pull the audio ourselves
    onsets, written = [], 0
    noteon, write_float = ffi.rt['noteon'], ffi.rt['write_float']

    def on_write(synth, count, *args):
        nonlocal written
        written += count
        return write_float(synth, count, *args)

    def on_note(synth, channel, note, velocity):
        # Timed by the audio actually rendered so far, not by the schedule. The
        # synth applies events from its next 64-frame block, so round up to it;
        # same convention as the player's `rendered`.
        onsets.append((channel, note, -(-written // BLOCK) * BLOCK))
        return noteon(synth, channel, note, velocity)
    engine._ffi = ffi_mod.FluidSynthFFI(
        fn=ffi.fn, rt={**ffi.rt, 'noteon': on_note, 'write_float': on_write})
    engine.load(data, tempo_map)
    engine.play()
    out = np.zeros((frames, 2), np.float32)
    buf = (ctypes.c_float * (BLOCK * 2))()
    for i in range(0, frames - BLOCK, BLOCK):
        engine.render(buf, BLOCK)
        out[i:i + BLOCK] = np.frombuffer(buf, np.float32).reshape(-1, 2)
    engine.shutdown()
    return out, onsets


def onset_differences(player, seq):
    '''[(player frame, sequencer frame - player frame)], pairing the nth hit of
    each (channel, note) in one with the nth in the other.
    '''
    def by_key(onsets):
        d = {}
        for ch, note, frame in onsets:
            d.setdefault((ch, note), []).append(frame)
        return d
    a, b = by_key(player), by_key(seq)
    return sorted((x, y - x) for key in a for x, y in zip(a[key], b.get(key, [])))


def compare(job) -> tuple[str, bool]:
    path, bin_dir, soundfont = job
    ffi = ffi_mod.load(bin_dir)
    mid = mido.MidiFile(path, clip=True)
    data, _, _ = channel_remap.remap_channels(mid)
    frames = int((mid.length + 2) * RATE)
    player, on_p = render_player(ffi, bin_dir, soundfont, data, frames)
    seq, on_s = render_sequencer(ffi, soundfont, data, TempoMap.from_midi(mid), frames)

    level = 20 * np.log10(np.sqrt((seq ** 2).mean()) / np.sqrt((player ** 2).mean()))
    diffs = np.array([d for _, d in onset_differences(on_p, on_s)]) / RATE * 1000
    if not len(diffs):
        ok = len(on_p) == len(on_s)
        return (f'{os.path.basename(path)[:42]:42} {level:+6.2f}dB '
                f'{len(on_p):5}/{len(on_s):<5} {"ok" if ok else "FAIL":>36}'), ok
    quarter = max(1, len(diffs) // 4)
    largest = np.abs(diffs).max()
    drift = diffs[-quarter:].mean() - diffs[:quarter].mean()
    ok = bool(len(on_p) == len(on_s) and abs(level) <= MAX_LEVEL_DB
              and largest <= MAX_ONSET_MS and abs(drift) <= MAX_DRIFT_MS)
    return (f'{os.path.basename(path)[:42]:42} {level:+6.2f}dB '
            f'{len(on_p):5}/{len(on_s):<5} {diffs.mean():+6.2f} {largest:6.2f}ms '
            f'{drift:+6.2f}ms {"ok" if ok else "FAIL"}'), ok


def main() -> None:
    audio = settings.load()['audio']
    paths = sys.argv[1:] or sorted(glob.glob(os.path.join(ROOT, 'midiTracks', '*.mid')))
    print(f'{"file":42} {"level":>8} {"notes":>11} {"onset mean / max":>16} {"drift":>8}')
    with ProcessPoolExecutor(WORKERS) as pool:
        jobs = [(p, audio['fluidsynth_bin'], audio['soundfont']) for p in paths]
        all_ok = True
        for line, ok in pool.map(compare, jobs):
            print(line, flush=True)
            all_ok &= ok
    sys.exit(0 if all_ok else 1)


if __name__ == '__main__':
    main()
