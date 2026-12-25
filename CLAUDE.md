# MidiVis: Claude context

A MIDI player, visualizer, recorder and practice tool. pygame draws the window and
handles input; FluidSynth, called through ctypes, makes the sound. Only Windows has been
run.

This is a rewrite of the older MidiVis repo. Its plan and session-by-session history are
in [FullRewritePlan.md](documentation/architecture/FullRewritePlan.md) and
[FullRewriteStatus.md](documentation/architecture/FullRewriteStatus.md). Start with the top
of Status for what's untested or still open. "Plan Part N" and "Milestone N" in
comments refer to these.

## Commands

```
python -m pip install -r requirements.txt        # to run
python -m pip install -r requirements-dev.txt    # to also package and compare backends
python main.py
python -m unittest discover -s tests             # a few seconds; no audio or MIDI hardware
python tools/compare_backends.py                 # both audio backends, rendered offline
python tools/build_atlas.py                      # after changing the notation glyph list or sizes
python -m PyInstaller --noconfirm tools/midivis.spec    # packaged app in dist/MidiVis
```

- Developed on Python 3.14. The `pygame` module must come from **pygame-ce**; having
  `pygame` installed as well breaks it.
- FluidSynth 3 (`libfluidsynth-3.dll`) and an `.sf2` SoundFont are installed separately.
  The app searches common folders on first run, then asks (`midivis/audio/setup.py`).
- Settings are in `%APPDATA%\MidiVis2\settings.json`. Defaults, with comments, are in
  `midivis/settings.py`. The app rewrites the file on exit, so close it before editing.
  Set `APPDATA` to another folder to run without touching the user's settings.
- Recording changes the open MIDI file, so test it on a copy, not on `midiTracks/`.

## Layout

```
main.py              startup, menus, main loop
midivis/
  app.py             App: the open song, playback, recording, live notes, practice
  settings.py        load and save settings.json
  audio/
    engine.py        AudioEngine, the interface of both backends
    fluid_player.py  backend using FluidSynth's own player (the default)
    sequencer.py     backend with our own sample-accurate sequencer
    factory.py       settings -> backend
    devices.py       output devices, for the sequencer
    fluidsynth_ffi.py  ctypes bindings; platform-specific names
    setup.py         finding FluidSynth and the SoundFont
  midi/
    model.py         TempoMap, MeterMap, NoteEvent, Timeline
    load.py          MIDI file -> Timeline, track names, measures
    analyze.py       tempo, time signature, key (read or detected)
    channel_remap.py a channel of its own for every track
    quantize.py      note values, and snapping to a grid
    spelling.py      sharps and flats for a key
    recorder.py      recording and saving a take
    instruments.py   General MIDI names
  input/
    manager.py       owns all inputs, notices devices coming and going
    keyboard_input.py, rtmidi_input.py, drum_pads.py    the inputs
    roles.py         piano / drum_pads / ignore, per device and channel
    device_enum.py, port_helper.py    lists MIDI ports in a child process
  notation/
    engraver.py      notes -> notation, once per song; no drawing
    glyphs.py        reads the glyph images in assets/atlas
  practice/
    session.py       practice settings and score
    scoring.py       matches key presses to expected notes
    hands.py         which hand plays a note
  render/
    dashboard.py     left panel: files, transport, track list, record panel
    slots/           the stacked panels; slot_manager.py lays them out
    widgets/         button, menu, scrollbar, text input, key geometry
    theme.py         every color, dark and light
    toast.py         messages to the user
tools/               commands above, plus the packaged app's entry point
tests/               unittest, mostly one file per module
```

Module docstrings explain the design in more detail. Read them before changing a module,
`sequencer.py`'s above all.

## How it fits together

**Loading.** `App.load()` reads the file, builds the `Timeline` and notation, remaps
channels, and gives the engine the resulting MIDI *bytes*. If anything fails, the current
song stays open.

**Time.** The engine owns the clock: use `App.elapsed`, never a timer of your own.
Positions are song seconds, so at 50% practice tempo they advance half as fast.
`App.heard_elapsed` is that minus the output latency, and is what key presses are judged
against. Notes are stored in ticks; convert only with `TempoMap`, and find barlines only
with `MeterMap`.

**Audio backends.** Chosen in the Audio menu and swappable while playing
(`App.set_engine`). Practice tempo, count-in and seamless loops need the sequencer
(`practice_timing`); on the player, loops are done by seeking.

**Muting** is per channel. That's why loading gives each track its own channel, as far as
the 15 melodic ones go; channel 9 is always drums. Muting one *hand* removes its notes
from the bytes instead.

**Live notes** play on a channel the song doesn't use, so they can't change its
instruments. MIDI keyboards call into `App` from driver threads.

**Recording** locks play position and practice settings until the take is saved. A take
is never dropped: if it can't be added to the song, it's saved as a file next to it.

**Drawing.** Each slot gets its rectangle, the `App`, fonts and settings every frame.
Take colors from the theme, never literals, or the light theme breaks. To add a slot,
subclass `SlotBase`, export it from `render/slots/__init__.py`, and add it to the slot
list and `_slots_items()` in `main.py`.

## Things that will bite you

- **`sequencer.py`'s audio callback** follows four threading rules, listed in its
  docstring. Breaking them causes dropouts or a deadlock.
- **`fluid_player.py`'s odd seek, retry and callback handling** works around real
  FluidSynth behavior. Don't tidy it up.
- **Never pass FluidSynth a Python function for logging.** It can deadlock with the
  sequencer.
- **Never list MIDI ports in the app's own process.** It freezes the window, even from
  another thread.
- **The packaged app has no console**, and `sys.executable` is the app itself. Report
  errors with `App.notify()`; printed text goes to `log.txt` beside `settings.json`.
- **File dialogs use tkinter.** ctypes and subprocess versions were tried in the old app
  and abandoned.
- **Audio pauses while the window is dragged or resized** on Windows. It comes from
  pygame and has no easy fix.
