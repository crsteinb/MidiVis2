'''Properties slot — file metadata panel with expand/collapse. Ported from
the old ui/slots/properties.py; Milestone 5 restores the recording-state
indicator and the MIDI-input-device column that Milestone 3 deferred
(neither `recorder` nor `input/` existed yet at that point).
'''
from __future__ import annotations

import os

import pygame

from midivis.midi.instruments import drum_kit_name, gm_name
from midivis.render.fonts import symbol_font
from midivis.render.slots.slot_base import SlotBase, draw_handle, HANDLE_W

MIN_H = 36
BTN_W = 22
ROW_H = 18
PAD = 8


class PropertiesSlot(SlotBase):
    fixed_height = MIN_H

    def __init__(self) -> None:
        super().__init__('properties')

    # ── Height helpers ───────────────────────────────────────────────────

    def expanded_height(self, app) -> int:
        instruments = getattr(app, 'instruments', {})
        n_left = 0
        if app.loaded:
            n_left = 6   # File, Size, Tracks, Key, Time, Tempo — see row() calls below
            if instruments:
                unique_count = len({p for progs in instruments.values() for p in progs})
                n_left += 1 + unique_count
            if getattr(app, 'channel_remap_warnings', None):
                n_left += len(app.channel_remap_warnings)
        n_right = 0
        input_manager = getattr(app, 'input_manager', None)
        if input_manager is not None:
            n_right = 1 + len(input_manager.inputs)
        n_rows = max(n_left, n_right, 1)
        return MIN_H + PAD + n_rows * ROW_H + PAD

    # ── Events ───────────────────────────────────────────────────────────

    def handle_event(self, event, rect, app):
        '''Returns "properties_toggle" if the +/- button was clicked, else False.'''
        if (event.type == pygame.MOUSEBUTTONDOWN and event.button == 1
                and _btn_rect(rect).collidepoint(event.pos)):
            app.properties_expanded = not app.properties_expanded
            return 'properties_toggle'
        return False

    # ── Rendering ────────────────────────────────────────────────────────

    def draw(self, screen, rect, app, fonts, settings) -> None:
        rx, ry, rw, rh = rect.x, rect.y, rect.width, rect.height
        pal = self.get_pal(settings)
        small = fonts['small']
        font = fonts['normal']

        draw_handle(screen, rx, ry, rh, pal)
        ix = rx + HANDLE_W
        iw = rw - HANDLE_W

        pygame.draw.rect(screen, pal['props_bg'], (ix, ry, iw, rh))

        btn = _btn_rect(rect)
        pygame.draw.rect(screen, pal['props_btn_bg'], btn, border_radius=3)
        cx, cy = btn.centerx, btn.centery
        fg = pal['props_btn_fg']
        arm, thick = 5, 2
        pygame.draw.rect(screen, fg, (cx - arm, cy - thick // 2, arm * 2, thick))
        if not getattr(app, 'properties_expanded', False):
            pygame.draw.rect(screen, fg, (cx - thick // 2, cy - arm, thick, arm * 2))

        recorder_state = getattr(getattr(app, 'recorder', None), 'state', None)
        recorder_state_name = getattr(recorder_state, 'name', None)
        is_recording = recorder_state_name == 'RECORDING'
        is_armed = recorder_state_name == 'ARMED'

        if app.loaded:
            fname = os.path.basename(app.midi_path)
            num, den = app.time_sig
            stats = f'{app.key_sig or "—"}  {num}/{den}  {int(app.bpm)} BPM'
            text_y = ry + (MIN_H - font.get_height()) // 2
            name_surf = font.render(fname, True, pal['props_text'])
            screen.blit(name_surf, (ix + PAD, text_y))
            screen.blit(font.render(stats, True, pal['props_dim']),
                        (ix + PAD + name_surf.get_width() + 8, text_y))
        else:
            screen.blit(small.render('No file loaded', True, pal['props_dim']),
                        (ix + PAD, ry + (MIN_H - small.get_height()) // 2))

        # Recording instrument name (right-aligned, left of the +/- button) --
        # always set on App (defaults to gm_name(0)), shown only while the
        # arm panel is open or actively recording so it doesn't clutter the
        # collapsed bar the rest of the time.
        rec_name = getattr(app, '_rec_preview_name', '')
        if rec_name and (is_recording or is_armed):
            name_srf = font.render(rec_name, True, pal['props_text'])
            name_x = ix + iw - BTN_W - 6 - 6 - name_srf.get_width()
            text_cy = ry + (MIN_H - name_srf.get_height()) // 2
            if is_recording:
                dot_r = 4
                pygame.draw.circle(screen, pal['arm_record_dot'],
                                    (name_x - dot_r - 4, ry + MIN_H // 2), dot_r)
            screen.blit(name_srf, (name_x, text_cy))

        if not getattr(app, 'properties_expanded', False):
            return

        pygame.draw.line(screen, pal['props_sep'], (ix, ry + MIN_H), (ix + iw, ry + MIN_H))

        col_split = ix + iw // 2
        y = ry + MIN_H + PAD
        y2 = ry + MIN_H + PAD

        def row(label, value, color=None):
            nonlocal y
            if y + ROW_H > ry + rh:
                return
            screen.blit(small.render(label, True, pal['props_dim']), (ix + PAD, y))
            screen.blit(small.render(value, True, color or pal['props_text']), (ix + PAD + 76, y))
            y += ROW_H

        # Left column: file metadata.
        if app.loaded:
            fname = os.path.basename(app.midi_path)
            try:
                fsize = _fmt_size(os.path.getsize(app.midi_path))
            except OSError:
                fsize = '?'
            num, den = app.time_sig

            row('File', fname)
            row('Size', fsize)
            row('Tracks', str(len(app.tracks)))
            row('Key', app.key_sig or '—')
            row('Time', f'{num}/{den}')
            row('Tempo', f'{int(app.bpm)} BPM')

            instruments = getattr(app, 'instruments', {})
            track_channels = getattr(app, 'track_channels', {})
            if instruments and y + ROW_H <= ry + rh:
                seen, unique = set(), []
                for tid, progs in instruments.items():
                    is_drum = 9 in track_channels.get(tid, set())
                    for p in progs:
                        name = drum_kit_name(p) if is_drum else gm_name(p)
                        if name not in seen:
                            seen.add(name)
                            unique.append(name)
                screen.blit(small.render('Instruments', True, pal['props_dim']), (ix + PAD, y))
                y += ROW_H
                for name in unique:
                    if y + ROW_H > ry + rh:
                        break
                    screen.blit(small.render(name, True, pal['props_text']), (ix + PAD + 8, y))
                    y += ROW_H

            # Channel-remap warnings (Milestone 5's channel_remap edge-case
            # fix: >15 melodic tracks or multiple drum tracks forced to
            # share a mute group -- see midi/channel_remap.py).
            for msg in getattr(app, 'channel_remap_warnings', []):
                if y + ROW_H > ry + rh:
                    break
                screen.blit(small.render(f'⚠ {msg}', True, pal['props_warning']), (ix + PAD, y))
                y += ROW_H

        # Right column: MIDI inputs.
        input_manager = getattr(app, 'input_manager', None)
        midi_inputs = input_manager.inputs if input_manager is not None else []

        if midi_inputs:
            pygame.draw.line(screen, pal['props_sep'],
                              (col_split, ry + MIN_H + PAD), (col_split, ry + rh - PAD))
            rx2 = col_split + PAD
            if y2 + ROW_H <= ry + rh:
                screen.blit(small.render('MIDI Inputs', True, pal['props_dim']), (rx2, y2))
                y2 += ROW_H

            for inp in midi_inputs:
                if y2 + ROW_H > ry + rh:
                    break
                icon_ch = '⌨' if inp.device_id == '__computer__' else (
                    '♪' if inp.device_id == '__drum_pads__' else '◈')
                icon_srf = symbol_font(small.get_height()).render(icon_ch, True, pal['props_text'])
                name_srf = small.render(f' {inp.display_name}', True, pal['props_text'])
                status = 'muted' if inp.muted else 'connected'
                s_col = pal['props_dim'] if inp.muted else pal['props_text']
                s_surf = small.render(status, True, s_col)
                icon_y = y2 + (ROW_H - icon_srf.get_height()) // 2
                text_y2 = y2 + (ROW_H - name_srf.get_height()) // 2
                screen.blit(icon_srf, (rx2, icon_y))
                screen.blit(name_srf, (rx2 + icon_srf.get_width(), text_y2))
                screen.blit(s_surf, (ix + iw - PAD - s_surf.get_width(), text_y2))
                y2 += ROW_H


def _btn_rect(rect):
    return pygame.Rect(rect.right - BTN_W - 6, rect.y + (MIN_H - 20) // 2, BTN_W, 20)


def _fmt_size(n_bytes):
    if n_bytes < 1024:
        return f'{n_bytes} B'
    if n_bytes < 1048576:
        return f'{n_bytes / 1024:.1f} KB'
    return f'{n_bytes / 1048576:.1f} MB'
