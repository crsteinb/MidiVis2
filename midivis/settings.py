'''User settings persistence for MidiVis. Saved to %APPDATA%/MidiVis2/settings.json.

Atomic-write pattern carried forward as-is from the old MidiVis repo (settings.py,
called out as "solid" in the rewrite plan) — write to a temp file then os.replace()
so a crash mid-write can't corrupt the settings file.
'''

import copy
import os
import json
import shutil
import tempfile

SETTINGS_DIR = os.path.join(os.environ.get(
    'APPDATA', os.path.expanduser('~')), 'MidiVis2')
SETTINGS_FILE = os.path.join(SETTINGS_DIR, 'settings.json')
MAX_RECENT = 5

_DEFAULTS = {
    'recent_files': [],   # list of absolute paths, most recent first
    'theme': 'dark',       # 'dark' | 'light'
    'midi_inputs': {},
    'recording': {
        'channel': 0,
        'program': 0,
        # "Grid + strength" recording quantization (Plan Part 3.2 / Milestone
        # 5) -- fixes live-played takes drifting off the bar grid.
        # quantize_grid names the grid like a note value (16 = nearest 1/16
        # note, 0 = off); quantize_strength is a 0-100 percent dial (100% =
        # hard snap, 0% = untouched). See midi/quantize.quantize_recorded_note.
        'quantize_grid': 16,
        'quantize_strength': 100,
    },
    'audio': {
        'fluidsynth_bin': '',  # folder containing libfluidsynth-3.dll
        'soundfont': '',       # path to a .sf2 file
        'backend': 'fluid_player',  # 'fluid_player' | 'sequencer'
        # fluid_player backend only: 'auto' (first that works) or a FluidSynth
        # driver name to try first, e.g. 'wasapi' | 'dsound' | 'waveout'
        'driver': 'auto',
    },
    'practice': {   # see practice/session.py
        'tempo_percent': 100,
        'hand': 'both',      # 'both' | 'right' | 'left'
        'playback': 'all',   # 'all' | 'others' | 'mine'
        'count_in': True,
        # Subtracted from every key press when scoring. For equipment with a delay
        # the system doesn't report, such as Bluetooth headphones.
        'timing_offset_ms': 0,
    },
    'notation': {
        # "Note accuracy threshold" for the traditional view: snap each
        # note's onset/release to the nearest 1/N note before engraving, so
        # ordinary performance timing noise (a note released a touch late,
        # a slightly-early legato attack) doesn't read as a spurious
        # overlap or gap in the printed page. 0 disables snapping (exact
        # MIDI timing). See midi/quantize.py's snap_note_span.
        'snap_grid': 32,
    },
}


def load():
    '''Load settings from disk. Returns defaults for any missing keys.'''
    if not os.path.isfile(SETTINGS_FILE) or os.path.getsize(SETTINGS_FILE) == 0:
        return _defaults_copy()
    try:
        with open(SETTINGS_FILE, 'r', encoding='utf-8') as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError('not a JSON object')
    except Exception as e:
        print(f'Failed to load settings: {e}')
        _keep_bad_file()
        return _defaults_copy()
    _fill_in(data, _DEFAULTS)
    # Drop any recent files that no longer exist on disk
    data['recent_files'] = [
        p for p in data['recent_files'] if isinstance(p, str) and os.path.isfile(p)]
    return data


def _fill_in(data, defaults):
    '''Add missing keys and replace values of the wrong type, leaving the rest.'''
    for k, default in defaults.items():
        if k in data and _same_type(data[k], default):
            if isinstance(default, dict):
                _fill_in(data[k], default)
            continue
        if k in data:
            print(f'Ignoring invalid setting {k!r}: {data[k]!r}')
        data[k] = copy.deepcopy(default)


def _same_type(value, default):
    if isinstance(default, int) and not isinstance(default, bool):   # bools are ints
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return isinstance(value, type(default))


def _keep_bad_file():
    '''The app saves settings right after loading them, so set an unreadable file
    aside first: it may only have a typo in it.
    '''
    n = 1
    while os.path.exists(path := f'{SETTINGS_FILE}.bad{n}'):
        n += 1
    try:
        shutil.copy2(SETTINGS_FILE, path)
        print(f'The unreadable settings file was kept as {path}')
    except OSError as e:
        print(f'Could not keep a copy of the unreadable settings file: {e}')


def save(settings):
    '''Persist settings to disk atomically so a crash can't leave a corrupt file.'''
    os.makedirs(SETTINGS_DIR, exist_ok=True)
    try:
        fd, tmp = tempfile.mkstemp(dir=SETTINGS_DIR, suffix='.tmp')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump(settings, f, indent=2)
            os.replace(tmp, SETTINGS_FILE)
        except Exception:
            os.unlink(tmp)
            raise
    except Exception as e:
        print(f'Failed to save settings: {e}')


def add_recent_file(settings, path):
    '''Prepend path to recent_files, deduplicate, cap at MAX_RECENT, then save.'''
    recent = [r for r in settings.get('recent_files', []) if r != path]
    recent.insert(0, path)
    settings['recent_files'] = recent[:MAX_RECENT]
    save(settings)


def _defaults_copy():
    return copy.deepcopy(_DEFAULTS)
