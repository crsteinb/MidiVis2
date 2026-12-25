'''MidiVis entry point.

Milestone 3 (UI shell + widgets + slots) replaces Milestone 2's deliberately
throwaway 900x220 debug window with the real app shell: menu bar, dashboard
(file open + track list/mute), and the SlotManager-driven panel stack
(timeline, bars, keyboard, properties) — Plan Part 4's "feature parity with
today's app apart from traditional notation." Only the settings/audio-setup/
engine-construction bootstrapping from Milestone 2's main.py survives; the
window/rendering code is new.
'''
from __future__ import annotations

import os
import signal

import pygame

from midivis import settings as cfg
from midivis.app import App
from midivis.audio import setup as audio_setup
from midivis.audio import factory
from midivis.audio.fluidsynth_ffi import DRIVERS
from midivis.input.manager import InputManager
from midivis.midi import quantize
from midivis.midi.recorder import RecordState
from midivis.render import fonts as fonts_mod
from midivis.render import toast
from midivis.render.dashboard import Dashboard
from midivis.render.slots import (
    DrumPadSlot, KeyboardSlot, PracticeSlot, PropertiesSlot, SheetSlot, SlotManager, TimelineSlot)
from midivis.render.theme import get_theme
from midivis.render.widgets.menu import MenuBar, MenuItem, TopMenu

WIN_W, WIN_H = 1200, 720
LEFT_W = 150
MENU_H = 24
MIN_WIN_W, MIN_WIN_H = 640, 400


def _content_rect(win_w: int, win_h: int) -> pygame.Rect:
    return pygame.Rect(LEFT_W, MENU_H, win_w - LEFT_W, win_h - MENU_H)


def _open_file_dialog() -> str | None:
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    root.attributes('-topmost', True)
    path = filedialog.askopenfilename(
        title='Open MIDI file', filetypes=[('MIDI files', '*.mid *.midi'), ('All files', '*.*')])
    root.destroy()
    return path or None


def run() -> None:
    signal.signal(signal.SIGINT, lambda *_: os._exit(1))

    user_settings = cfg.load()
    if not audio_setup.ensure_audio_paths(user_settings):
        print('FluidSynth setup incomplete — cannot continue without a '
              'FluidSynth install and a SoundFont file.')
        return
    cfg.save(user_settings)
    audio_cfg = user_settings['audio']

    pygame.mixer.pre_init(0, 0, 0, 0)  # audio is handled by FluidSynth, not pygame's mixer
    pygame.init()
    flags = pygame.RESIZABLE | pygame.DOUBLEBUF
    screen = pygame.display.set_mode((WIN_W, WIN_H), flags)
    pygame.display.set_caption('MidiVis')
    win_w, win_h = WIN_W, WIN_H
    clock = pygame.time.Clock()
    fonts = fonts_mod.get_fonts()

    app = App(factory.create_engine_or_fallback(audio_cfg))
    app.notation_snap_grid = user_settings.get('notation', {}).get(
        'snap_grid', quantize.DEFAULT_SNAP_GRID)

    # Milestone 5: MIDI input (computer keyboard / hardware / on-screen drum
    # pads) all route through one InputManager, which needs bound methods on
    # `app` as callbacks -- so it's constructed after App rather than
    # injected into it the way `engine` is.
    app.input_manager = InputManager(
        piano_note_on=app.input_note_on, piano_note_off=app.input_note_off,
        drum_note_on=app.drum_note_on, drum_note_off=app.drum_note_off,
        cc_callback=app.live_cc)
    app.input_manager.load_settings(user_settings)
    app.input_manager.start()
    app.practice.load_settings(user_settings.get('practice', {}))

    dashboard = Dashboard(left_w=LEFT_W, menu_h=MENU_H)
    slot_manager = SlotManager([
        TimelineSlot(),
        SheetSlot(),
        PracticeSlot(),   # shown while practice mode is on, see the main loop
        KeyboardSlot(),
        DrumPadSlot(),
        PropertiesSlot(),
    ])
    slot_manager.toggle_visible('drum_pads')   # opt-in via View > Slots, not shown by default

    def _file_items() -> list[MenuItem]:
        recent = user_settings.get('recent_files', [])
        items = [MenuItem('new_file', 'New File...'), MenuItem('open', 'Open...')]
        if recent:
            items.append(MenuItem('sep', separator=True))
            items.append(MenuItem('recent', 'Recent Files', submenu_fn=_recent_items))
        return items

    def _recent_items() -> list[MenuItem]:
        recent = user_settings.get('recent_files', [])
        if not recent:
            return [MenuItem('none', '(no recent files)', enabled=False)]
        return [MenuItem(f'recent:{p}', os.path.basename(p)) for p in recent]

    def _view_items() -> list[MenuItem]:
        return [
            MenuItem('theme', 'Color Theme', submenu_fn=_theme_items),
            MenuItem('slots', 'Slots', submenu_fn=_slots_items),
            MenuItem('note_accuracy', 'Note Accuracy', submenu_fn=_note_accuracy_items),
        ]

    def _keyboard_items() -> list[MenuItem]:
        muted = app.input_manager.computer_keyboard.muted if app.input_manager else False
        return [MenuItem('kb_toggle', 'Computer Keyboard Input', checked=not muted)]

    # Checkmarks show the engine actually running, which differs from the setting
    # if startup had to fall back. Disabled mid-recording: the swap reloads the
    # file into a new engine, which would put a gap in the take.
    def _audio_items() -> list[MenuItem]:
        current = app.engine.backend_id if app.engine else None
        idle = app.recorder.state == RecordState.IDLE
        items = [MenuItem(f'audio_backend:{bid}', label, checked=(bid == current), enabled=idle)
                 for bid, label in factory.BACKENDS.items()]
        if current == 'fluid_player':
            items += [MenuItem('sep', separator=True),
                      MenuItem('audio_driver', 'Player Driver', submenu_fn=_audio_driver_items)]
        return items

    def _audio_driver_items() -> list[MenuItem]:
        current = audio_cfg.get('driver', 'auto')
        idle = app.recorder.state == RecordState.IDLE
        return [MenuItem(f'audio_driver:{d}', 'Auto' if d == 'auto' else d,
                         checked=(d == current), enabled=idle)
                for d in ('auto', *DRIVERS)]

    def _change_audio(**changes) -> None:
        '''Apply + save new audio settings, or leave everything as it was if the
        new engine can't start.
        '''
        try:
            app.set_engine(factory.create_engine({**audio_cfg, **changes}))
        except Exception as e:
            app.notify(f'Audio switch failed, keeping the current engine: {e}')
            return
        audio_cfg.update(changes)
        cfg.save(user_settings)

    def _theme_items() -> list[MenuItem]:
        current = user_settings.get('theme', 'dark')
        return [
            MenuItem('theme:dark', 'Dark', checked=(current == 'dark')),
            MenuItem('theme:light', 'Light', checked=(current == 'light')),
        ]

    # "Note accuracy threshold" for the traditional (sheet music) view --
    # readability over exact MIDI timing (see midi/quantize.py's
    # snap_note_span). 0 = exact timing, no snapping.
    _SNAP_GRID_OPTIONS = [
        (0, 'Exact Timing'), (16, "1/16 Note"), (32, "1/32 Note (Recommended)"), (64, "1/64 Note"),
    ]

    def _note_accuracy_items() -> list[MenuItem]:
        current = user_settings.get('notation', {}).get('snap_grid', quantize.DEFAULT_SNAP_GRID)
        return [MenuItem(f'snap_grid:{value}', label, checked=(current == value))
                for value, label in _SNAP_GRID_OPTIONS]

    def _slots_items() -> list[MenuItem]:
        entries = [('timeline', 'Timeline'), ('sheet', 'Sheet'),
                   ('practice', 'Practice'), ('keyboard', 'Keyboard'),
                   ('drum_pads', 'Drum Pads'), ('properties', 'Properties')]
        return [MenuItem(f'slot_toggle:{sid}', label, checked=slot_manager.is_visible(sid))
                for sid, label in entries]

    menu = MenuBar([
        TopMenu('file', 'File', _file_items, width=200, submenu_width=240),
        # 210 (was 145) -- 145 was sized for Color Theme/Slots' short labels
        # only; "1/32 Note (Recommended)" (the Note Accuracy submenu's
        # longest item) needed ~189px including its checkmark, so 145
        # clipped it. All of the View top-menu's submenus share one width
        # (Dropdown/TopMenu don't support a per-submenu size), so this
        # widens Color Theme/Slots too -- harmless, just some empty space
        # to the right of their short labels.
        TopMenu('view', 'View', _view_items, width=200, submenu_width=210),
        TopMenu('keyboard', 'Keyboard', _keyboard_items, width=220),
        TopMenu('audio', 'Audio', _audio_items, width=230, submenu_width=140),
    ], height=MENU_H)

    def _sync_practice_slot() -> None:
        if slot_manager.is_visible('practice') != app.practice.enabled:
            slot_manager.toggle_visible('practice')

    def _cleanup() -> None:
        if app.input_manager:
            app.input_manager.save_settings(user_settings)
            app.practice.save_settings(user_settings.setdefault('practice', {}))
            cfg.save(user_settings)
        app.shutdown()

    import atexit
    atexit.register(_cleanup)

    recent = user_settings.get('recent_files', [])
    if recent and os.path.isfile(recent[0]):
        dashboard.load_file(app, user_settings, recent[0])

    content = _content_rect(win_w, win_h)
    running = True

    while running:
        mouse_pos = pygame.mouse.get_pos()
        dashboard.update(mouse_pos, app)

        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                running = False

            if event.type == pygame.VIDEORESIZE:
                win_w = max(MIN_WIN_W, event.w)
                win_h = max(MIN_WIN_H, event.h)
                content = _content_rect(win_w, win_h)

            # Key releases always reach the piano, whatever has focus by now, or
            # the note would hang.
            if event.type == pygame.KEYUP and app.input_manager:
                app.input_manager.handle_event(event)

            action = menu.handle_event(event, fonts['normal'])
            if action in ('new_file', 'open'):
                menu.close()
                if action == 'new_file':
                    dashboard.new_file_dialog(app, user_settings)
                else:
                    dashboard.open_file_dialog(app, user_settings)
                continue
            if action and action.startswith('recent:'):
                dashboard.load_file(app, user_settings, action[len('recent:'):])
                continue
            if action and action.startswith('theme:'):
                user_settings['theme'] = action[len('theme:'):]
                cfg.save(user_settings)
                continue
            if action and action.startswith('snap_grid:'):
                value = int(action[len('snap_grid:'):])
                user_settings.setdefault('notation', {})['snap_grid'] = value
                cfg.save(user_settings)
                app.set_notation_snap_grid(value)
                continue
            if action and action.startswith('audio_backend:'):
                backend = action[len('audio_backend:'):]
                if app.engine is None or backend != app.engine.backend_id:
                    _change_audio(backend=backend)
                continue
            if action and action.startswith('audio_driver:'):
                # Only offered while the player is running -- possibly as a startup
                # fallback, so the saved backend may still be the sequencer.
                _change_audio(backend='fluid_player', driver=action[len('audio_driver:'):])
                continue
            if action == 'slot_toggle:practice':
                app.set_practice_enabled(not app.practice.enabled)
                continue
            if action and action.startswith('slot_toggle:'):
                slot_manager.toggle_visible(action[len('slot_toggle:'):])
                continue
            if action == 'kb_toggle':
                if app.input_manager:
                    ck = app.input_manager.computer_keyboard
                    ck.muted = not ck.muted
                    if ck.muted:
                        ck.release_all()
                continue
            if action == 'consumed':
                continue

            # Floats over the slots, so it gets first refusal.
            if dashboard.handle_arm_panel_event(event, app, user_settings):
                continue

            _sync_practice_slot()
            slot_manager.handle_event(
                event, content, app,
                pre_reorder_cb=lambda e: dashboard.handle_dropdown_event(e, app),
                menu_open=menu.is_open,
            )

            # Global hotkeys are suppressed while the record-arm panel's
            # track-name field has focus -- otherwise Escape/Space typed
            # into the name would quit the app / toggle playback instead of
            # being ordinary text (dashboard.handle_panel_event, called
            # below, is what actually applies the keystroke to the field).
            if event.type == pygame.KEYDOWN and not dashboard.text_input_active:
                if event.key == pygame.K_ESCAPE:
                    running = False
                elif event.key == pygame.K_SPACE and app.loaded:
                    dashboard.toggle_play(app, user_settings)
                elif event.key == pygame.K_o and pygame.key.get_mods() & pygame.KMOD_CTRL:
                    path = _open_file_dialog()
                    if path:
                        dashboard.load_file(app, user_settings, path)
                elif event.key == pygame.K_k and pygame.key.get_mods() & pygame.KMOD_CTRL:
                    if app.input_manager:
                        ck = app.input_manager.computer_keyboard
                        ck.muted = not ck.muted
                        if ck.muted:
                            ck.release_all()

            dashboard.handle_panel_event(event, app, user_settings, menu)

            if (app.input_manager and event.type != pygame.KEYUP
                    and not dashboard.text_input_active):
                app.input_manager.handle_event(event)

        seek_delta = slot_manager.take_seek_delta()
        if seek_delta:
            app.seek(app.elapsed + seek_delta)

        app.update()
        _sync_practice_slot()
        pal = get_theme(user_settings)
        screen.fill((10, 10, 18))   # barely visible -- panels fully cover the window
        slot_manager.render(screen, content, app, fonts, user_settings)
        slot_manager.draw_drag_indicator(screen, content)
        dashboard.draw(screen, fonts, app, win_h, user_settings)
        menu.draw(screen, fonts['normal'], pal, win_w)
        toast.draw(screen, fonts['normal'], pal, app)
        pygame.display.flip()
        clock.tick(60)

    dashboard.stop_recording(app, user_settings)   # quitting mid-take saves it
    app.shutdown()
    pygame.quit()


if __name__ == '__main__':
    run()
