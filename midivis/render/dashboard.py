'''Left-panel dashboard — file open/new, playback controls, Bars/Traditional
view toggle, track list with per-track mute. Ported from the old
ui/dashboard.py, trimmed to Milestone 3's scope originally (no record-arm
panel, no per-track delete — both tied to the recording workflow, Milestone
5); the Bars/Traditional toggle was deferred to Milestone 4 (traditional
notation didn't exist yet) and is added here. Built on the shared Button
widget instead of a copy of it (Plan Part 3.4); the track dropdown is themed
via midivis.render.theme like everything else, closing the "Track dropdown
bypasses the theme system" bug Plan Part 2 called out in the old repo.
'''
from __future__ import annotations

import math

import mido
import pygame

from midivis import settings as cfg
from midivis.midi.instruments import drum_kit_name, gm_name
from midivis.midi.recorder import RecordState
from midivis.render.theme import get_theme
from midivis.render.widgets.button import Button
from midivis.render.widgets.text_input import TextInput


# ─── Icons ────────────────────────────────────────────────────────────────

def _icon_new(screen, rect, enabled):
    cx, cy = rect.left + 18, rect.centery
    c = (140, 185, 230) if enabled else (55, 72, 90)
    pts = [(cx - 8, cy - 9), (cx + 4, cy - 9), (cx + 9, cy - 4), (cx + 9, cy + 9), (cx - 8, cy + 9)]
    pygame.draw.polygon(screen, c, pts)
    pygame.draw.lines(screen, tuple(min(v + 40, 255) for v in c), True, pts, 1)
    pc = (255, 255, 255) if enabled else (80, 80, 80)
    pygame.draw.line(screen, pc, (cx, cy - 2), (cx, cy + 3), 2)
    pygame.draw.line(screen, pc, (cx - 2, cy + 1), (cx + 3, cy + 1), 2)


def _icon_open(screen, rect, enabled):
    cx, cy = rect.left + 18, rect.centery
    c = (180, 160, 55) if enabled else (80, 72, 35)
    pts = [(cx - 9, cy + 6), (cx - 9, cy - 4), (cx - 3, cy - 4), (cx - 3, cy - 7),
           (cx + 9, cy - 7), (cx + 9, cy + 6)]
    pygame.draw.polygon(screen, c, pts)
    pygame.draw.lines(screen, (min(c[0] + 40, 255), min(c[1] + 40, 255), c[2]), True, pts, 1)


def _icon_play(screen, rect, enabled):
    cx, cy = rect.left + 18, rect.centery
    c = (0, 190, 65) if enabled else (0, 70, 28)
    pygame.draw.circle(screen, c, (cx, cy), 11)
    pygame.draw.polygon(screen, (255, 255, 255) if enabled else (60, 60, 60),
                         [(cx - 4, cy - 6), (cx - 4, cy + 6), (cx + 6, cy)])


def _icon_pause(screen, rect, enabled):
    cx, cy = rect.left + 18, rect.centery
    c = (210, 160, 30) if enabled else (80, 62, 18)
    pygame.draw.rect(screen, c, (cx - 7, cy - 8, 5, 16))
    pygame.draw.rect(screen, c, (cx + 2, cy - 8, 5, 16))


def _icon_reset(screen, rect, enabled):
    '''Circular arrow: an arc plus a triangular arrowhead at its start point,
    the tip pointing along the arc's direction of travel.
    '''
    cx, cy = rect.centerx, rect.centery
    c = (80, 150, 220) if enabled else (35, 60, 90)
    r = 7
    pygame.draw.arc(screen, c, (cx - r, cy - r, r * 2, r * 2),
                     math.radians(60), math.radians(330), 2)
    a = math.radians(60)
    tx, ty = cx + r * math.cos(a), cy - r * math.sin(a)
    tang_x, tang_y = -math.sin(a), -math.cos(a)   # direction of travel at the arc's start
    perp_x, perp_y = -tang_y, tang_x              # rotate 90 degrees -- the base of the arrowhead
    sz, w = 5, 2.5
    tip = (tx + sz * tang_x, ty + sz * tang_y)
    p1 = (tx + w * perp_x, ty + w * perp_y)
    p2 = (tx - w * perp_x, ty - w * perp_y)
    pygame.draw.polygon(screen, c, [tip, p1, p2])


def _icon_tracks(screen, rect, enabled):
    cx, cy = rect.left + 18, rect.centery
    c = (120, 185, 140) if enabled else (50, 72, 55)
    for i in range(3):
        pygame.draw.line(screen, c, (cx - 9, cy - 5 + i * 5), (cx + 7, cy - 5 + i * 5), 2)
    pygame.draw.line(screen, c, (cx + 5, cy + 5), (cx + 9, cy + 9), 2)
    pygame.draw.line(screen, c, (cx + 9, cy + 9), (cx + 13, cy + 5), 2)


def _icon_record(screen, rect, enabled):
    cx, cy = rect.left + 18, rect.centery
    c = (220, 48, 48) if enabled else (80, 40, 40)
    pygame.draw.circle(screen, c, (cx, cy), 9)
    pygame.draw.circle(screen, (min(c[0] + 40, 255), c[1], c[2]), (cx, cy), 9, 1)


def _icon_practice(screen, rect, enabled):
    '''Falling notes above a line.'''
    cx, cy = rect.left + 18, rect.centery
    c = (150, 130, 225) if enabled else (62, 56, 88)
    for x, y, h in ((-9, -9, 8), (-2, -4, 9), (5, -8, 6)):
        pygame.draw.rect(screen, c, (cx + x, cy + y, 5, h), border_radius=1)
    pygame.draw.line(screen, c, (cx - 10, cy + 8), (cx + 10, cy + 8), 2)


def _icon_keyboard_small(screen, rect, pal, active):
    '''Mini piano -- 4 white keys with 2 black-key nubs, centered in rect.'''
    c_white = pal['arm_toggle_border_active'] if active else pal['arm_toggle_border']
    c_black = pal['arm_bg']
    kw, kgap = 6, 1
    total_w = 4 * kw + 3 * kgap
    x0 = rect.centerx - total_w // 2
    y = rect.top + 3
    h = rect.height - 6
    for i in range(4):
        kr = pygame.Rect(x0 + i * (kw + kgap), y, kw, h)
        pygame.draw.rect(screen, c_white, kr, border_radius=1)
    bh = h * 6 // 10
    bw = 4
    for i in (0, 2):
        bx = x0 + i * (kw + kgap) + kw - 1
        pygame.draw.rect(screen, c_black, (bx, y, bw, bh))


def _icon_drum_small(screen, rect, pal, active):
    '''Drum head circle with two crossed sticks, centered in rect.'''
    c_head = pal['arm_toggle_border_active'] if active else pal['arm_toggle_border']
    cx, cy = rect.centerx, rect.centery
    r = 8
    pygame.draw.circle(screen, c_head, (cx, cy), r, 2)
    pygame.draw.line(screen, c_head, (cx - 5, cy - 5), (cx + 5, cy + 5), 2)
    pygame.draw.line(screen, c_head, (cx + 5, cy - 5), (cx - 5, cy + 5), 2)


def _fit_text(font, text, max_w):
    '''Return (display_str, truncated). Appends … if text does not fit max_w pixels.'''
    if font.size(text)[0] <= max_w:
        return text, False
    while text and font.size(text + '…')[0] > max_w:
        text = text[:-1]
    return (text + '…', True) if text else ('…', True)


def _create_empty_midi(path: str) -> None:
    mf = mido.MidiFile(type=1, ticks_per_beat=480)
    t = mido.MidiTrack()
    mf.tracks.append(t)
    t.append(mido.MetaMessage('set_tempo', tempo=500000, time=0))
    t.append(mido.MetaMessage('time_signature', numerator=4, denominator=4,
                               clocks_per_click=24, notated_32nd_notes_per_beat=8, time=0))
    t.append(mido.MetaMessage('end_of_track', time=0))
    mf.save(path)


# ─── Track dropdown ───────────────────────────────────────────────────────

class _TrackDropdown:
    ROW_H = 22
    DROP_W = 210
    MAX_ROWS = 12
    PAD = 5

    def __init__(self, button_rect, left_w):
        self.button_rect = pygame.Rect(button_rect)
        self._left_w = left_w
        self.open = False
        self.scroll_off = 0
        self._hover_row = -1

    def toggle(self, enabled):
        if enabled:
            self.open = not self.open
            if self.open:
                self.scroll_off = 0

    def close(self):
        self.open = False

    def collidepoint(self, pos, tracks):
        return self.open and self._panel_rect(len(tracks)).collidepoint(pos)

    def _sorted_tracks(self, app):
        tc = app.track_channels
        melodic = sorted((tid, name) for tid, name in app.tracks.items() if 9 not in tc.get(tid, set()))
        drums = sorted((tid, name) for tid, name in app.tracks.items() if 9 in tc.get(tid, set()))
        return melodic + drums, len(melodic)

    def _panel_rect(self, n_tracks):
        visible = min(n_tracks + 2, self.MAX_ROWS)
        h = visible * self.ROW_H + self.PAD * 2 + 4
        y = min(self.button_rect.top, pygame.display.get_surface().get_height() - h)
        return pygame.Rect(self._left_w, y, self.DROP_W, h)

    def _row_at(self, pos, n_tracks):
        panel = self._panel_rect(n_tracks)
        if not panel.collidepoint(pos):
            return None
        local_y = pos[1] - panel.top - self.PAD
        return None if local_y < 0 else local_y // self.ROW_H

    def handle_event(self, event, app) -> bool:
        if not self.open:
            return False
        sorted_trks, _ = self._sorted_tracks(app)
        n_tracks = len(sorted_trks)
        panel = self._panel_rect(n_tracks)
        max_off = max(0, n_tracks - (self.MAX_ROWS - 2))
        self.scroll_off = min(self.scroll_off, max_off)

        if event.type == pygame.MOUSEBUTTONDOWN:
            if self.button_rect.collidepoint(event.pos):
                return True   # the button itself toggles us; closing here would undo that
            if not panel.collidepoint(event.pos):
                self.close()
                return True
            if event.button == 1:
                row = self._row_at(event.pos, n_tracks)
                if row is not None:
                    if row == 0:
                        app.set_all_tracks(True)
                    elif row == 1:
                        app.set_all_tracks(False)
                    else:
                        idx = row - 2 + self.scroll_off
                        if 0 <= idx < len(sorted_trks):
                            app.toggle_track(sorted_trks[idx][0])
            elif event.button == 4:
                self.scroll_off = max(0, self.scroll_off - 1)
            elif event.button == 5:
                self.scroll_off = min(max_off, self.scroll_off + 1)
            return True

        if event.type == pygame.MOUSEMOTION:
            row = self._row_at(event.pos, n_tracks)
            self._hover_row = row if panel.collidepoint(event.pos) and row is not None else -1
            return False

        if event.type == pygame.MOUSEWHEEL:
            # No `pos` on wheel events -- use the live cursor. Consumed-but-
            # inert (matches the old main.py exclusion this replaces): wheel
            # over the open dropdown must not fall through to sheet
            # zoom/scroll, since the dropdown panel can visually overlap it.
            return panel.collidepoint(pygame.mouse.get_pos())

        return False

    def draw(self, screen, app, font, pal):
        if not self.open:
            return
        sorted_trks, n_melodic = self._sorted_tracks(app)
        n_tracks = len(sorted_trks)
        panel = self._panel_rect(n_tracks)
        all_checked = len(app.enabled_tracks) == n_tracks and n_tracks > 0
        none_checked = len(app.enabled_tracks) == 0

        pygame.draw.rect(screen, pal['track_bg'], panel, border_radius=5)
        pygame.draw.rect(screen, pal['track_border'], panel, 1, border_radius=5)

        fixed = [('All', all_checked), ('None', none_checked)]
        track_page = sorted_trks[self.scroll_off: self.scroll_off + self.MAX_ROWS - 2]
        all_rows = fixed + [(name, tid in app.enabled_tracks) for tid, name in track_page]

        # Long recorded-take names (e.g. "Track 3 - Acoustic Grand Piano -
        # Ch 2", auto-generated by the record-arm panel's name template)
        # routinely overflow the dropdown's fixed width -- truncate with an
        # ellipsis rather than letting text spill past the panel edge, and
        # show the full name in a tooltip while that row is hovered.
        max_w = panel.right - 10 - (panel.left + 27)
        tooltip_label = None
        tooltip_y = 0

        for i, (label, checked) in enumerate(all_rows):
            ry = panel.top + self.PAD + i * self.ROW_H
            hover = (i == self._hover_row)
            if hover:
                pygame.draw.rect(screen, pal['track_row_hov'],
                                  (panel.left + 2, ry, panel.width - 4, self.ROW_H - 1), border_radius=3)
            cb = pygame.Rect(panel.left + 8, ry + 4, 13, 13)
            pygame.draw.rect(screen, pal['track_bg'], cb, border_radius=2)
            pygame.draw.rect(screen, pal['track_border'], cb, 1, border_radius=2)
            if checked:
                pygame.draw.lines(screen, pal['track_check'], False,
                                   [(cb.left + 2, cb.centery), (cb.left + 5, cb.bottom - 3),
                                    (cb.right - 2, cb.top + 2)], 2)
            c = pal['track_text_hov'] if hover else pal['track_text']
            display, truncated = _fit_text(font, label, max_w)
            screen.blit(font.render(display, True, c), (panel.left + 27, ry + 4))
            if hover and truncated:
                tooltip_label = label
                tooltip_y = ry

        sep_y = panel.top + self.PAD + 2 * self.ROW_H - 1
        pygame.draw.line(screen, pal['track_sep'], (panel.left + 4, sep_y), (panel.right - 4, sep_y))

        n_drums = n_tracks - n_melodic
        if n_melodic > 0 and n_drums > 0:
            melodic_visible = max(0, n_melodic - self.scroll_off)
            if 0 < melodic_visible < (self.MAX_ROWS - 2):
                dsep_row = 2 + melodic_visible
                dsep_y = panel.top + self.PAD + dsep_row * self.ROW_H
                if panel.top < dsep_y <= panel.bottom:
                    pygame.draw.line(screen, pal['track_sep'],
                                      (panel.left + 4, dsep_y - 1), (panel.right - 14, dsep_y - 1))
                    lbl = font.render('Drums', True, pal['menu_dim'])
                    screen.blit(lbl, (panel.left + 27, dsep_y - lbl.get_height()))

        if tooltip_label is not None:
            tip_surf = font.render(tooltip_label, True, pal['menu_text'])
            pad = 5
            tw, th = tip_surf.get_width() + pad * 2, tip_surf.get_height() + pad * 2
            tx, ty = panel.right + 4, tooltip_y
            if tx + tw > screen.get_width():
                tx = panel.left - tw - 4
            pygame.draw.rect(screen, pal['drop_bg'], (tx, ty, tw, th), border_radius=4)
            pygame.draw.rect(screen, pal['drop_bor'], (tx, ty, tw, th), 1, border_radius=4)
            screen.blit(tip_surf, (tx + pad, ty + pad))


# ─── Record arm panel ─────────────────────────────────────────────────────

class _RecordArmPanel:
    '''New-recording-pass panel (Plan Part 3.6/Milestone 5). Ported from the
    old ui/dashboard.py's `_RecordArmPanel`, themed (Plan Part 3.4) instead
    of hardcoded literals, and using the shared `TextInput` widget for the
    track-name field instead of hand-rolled cursor/insert/delete code.
    '''
    W = 240
    # +104 vs the pre-quantization 264 for two extra rows (Grid, Strength --
    # Plan Part 3.2's "grid + strength" recording quantization dial, "exposed
    # in the Record-arm panel"), following the existing 46px row spacing.
    H = 368
    BTN_W = 106
    BTN_H = 28

    # Template variables substituted in the final track name.
    # ${instrument} -> GM name (melodic) or drum kit name (perc) of the
    # selected program; ${channel} -> selected channel number (1-based).
    _DEFAULT_TEMPLATE = '${base} - ${instrument} - Ch ${channel}'

    # Recording-quantization grid options cycled by the Grid row's arrows --
    # (grid_denominator, label). 0 = off (exact timing).
    _GRID_OPTIONS = [(0, 'Off'), (8, '1/8'), (16, '1/16'), (32, '1/32')]

    def __init__(self, left_w, menu_h):
        self._left_w = left_w
        self._menu_h = menu_h
        self._channel = 0
        self._program = 0
        self._is_drum = False
        self._used_channels: dict[int, str] = {}
        self._visible = False
        self._preview_cb = None
        self._track_base = 'Track 1'
        self._name = TextInput(self._DEFAULT_TEMPLATE)
        self._name_auto = True
        self._quantize_grid = 16
        self._quantize_strength = 100

    def _clamped_melodic_channel(self, ch: int) -> int:
        ch = max(0, min(15, ch))
        return 10 if ch == 9 else ch

    def _toggle_rects(self, r):
        mid_x = r.centerx
        w, h = 40, 24
        return (pygame.Rect(mid_x - w - 4, r.top + 96, w, h),
                pygame.Rect(mid_x + 4, r.top + 96, w, h))

    @property
    def visible(self) -> bool:
        return self._visible

    @property
    def channel(self) -> int:
        return self._channel

    @property
    def program(self) -> int:
        return self._program

    @property
    def is_drum(self) -> bool:
        return self._is_drum

    @property
    def text_input_active(self) -> bool:
        return self._visible and self._name.focused

    @property
    def track_name(self) -> str:
        '''Final track name with template variables substituted.'''
        inst = drum_kit_name(self._program) if self._is_drum else gm_name(self._program)
        return (self._name.text
                .replace('${base}', self._track_base)
                .replace('${instrument}', inst)
                .replace('${channel}', str(self._channel + 1)))

    @property
    def quantize_grid(self) -> int:
        return self._quantize_grid

    @property
    def quantize_strength(self) -> int:
        return self._quantize_strength

    def show(self, track_name: str, channel: int = 0, program: int = 0,
             preview_cb=None, used_channels: dict | None = None,
             quantize_grid: int = 16, quantize_strength: int = 100) -> None:
        self._is_drum = False
        self._used_channels = dict(used_channels) if used_channels else {}
        self._channel = self._clamped_melodic_channel(channel)
        self._program = max(0, min(127, program))
        self._visible = True
        self._preview_cb = preview_cb
        self._track_base = track_name
        self._name = TextInput(self._DEFAULT_TEMPLATE)
        self._name_auto = True
        self._quantize_grid = quantize_grid if quantize_grid in dict(self._GRID_OPTIONS) else 16
        self._quantize_strength = max(0, min(100, quantize_strength))
        if self._preview_cb:
            self._preview_cb(self._channel, self._program, self._is_drum)

    def hide(self) -> None:
        self._visible = False
        self._preview_cb = None
        self._name.focused = False

    def _rect(self) -> pygame.Rect:
        return pygame.Rect(self._left_w + 10, self._menu_h + 10, self.W, self.H)

    def _name_field_rect(self, r) -> pygame.Rect:
        return pygame.Rect(r.left + 8, r.top + 52, r.width - 16, 22)

    def _arrow_rects(self, row_y: int):
        r = self._rect()
        return (pygame.Rect(r.left + 8, row_y, 22, 22),
                pygame.Rect(r.right - 8 - 22, row_y, 22, 22))

    def _ensure_literal(self) -> None:
        '''Switch from template mode to editable literal text (once, on first edit).'''
        if self._name_auto:
            self._name.set_text(self.track_name)
            self._name_auto = False

    def handle_event(self, event, font=None) -> str | None:
        if not self._visible:
            return None

        if self._name.focused:
            if event.type == pygame.KEYDOWN:
                if event.key not in (pygame.K_RETURN, pygame.K_ESCAPE, pygame.K_TAB):
                    self._ensure_literal()
                self._name.handle_key(event)
                return 'consumed'

        if event.type != pygame.MOUSEBUTTONDOWN or event.button != 1:
            return None

        pos, r = event.pos, self._rect()
        if not r.collidepoint(pos):
            self._name.focused = False
            return None

        name_r = self._name_field_rect(r)
        if name_r.collidepoint(pos):
            self._ensure_literal()
            self._name.focused = True
            if font is not None:
                self._name.click_to_cursor(pos[0], name_r.left + 4, font)
            return 'consumed'
        self._name.focused = False

        # ── Type toggle ───────────────────────────────────────────────────
        mel_r, drm_r = self._toggle_rects(r)
        if mel_r.collidepoint(pos) and self._is_drum:
            self._is_drum = False
            self._channel = self._clamped_melodic_channel(self._channel)
            self._program = 0
            if self._preview_cb:
                self._preview_cb(self._channel, self._program, self._is_drum)
            return 'consumed'
        if drm_r.collidepoint(pos) and not self._is_drum:
            self._is_drum = True
            self._channel = 9
            self._program = 0
            if self._preview_cb:
                self._preview_cb(self._channel, self._program, self._is_drum)
            return 'consumed'

        ch_y, pr_y, gr_y, st_y = r.top + 132, r.top + 178, r.top + 224, r.top + 270
        ch_m, ch_p = self._arrow_rects(ch_y)
        pr_m, pr_p = self._arrow_rects(pr_y)
        gr_m, gr_p = self._arrow_rects(gr_y)
        st_m, st_p = self._arrow_rects(st_y)
        start_r = pygame.Rect(r.left + 8, r.bottom - self.BTN_H - 8, self.BTN_W, self.BTN_H)
        cancel_r = pygame.Rect(r.right - 8 - self.BTN_W,
                                r.bottom - self.BTN_H - 8, self.BTN_W, self.BTN_H)

        changed = False
        if not self._is_drum:
            # Melodic channel navigation -- skip channel 9 (drum-only).
            if ch_m.collidepoint(pos):
                new_ch = self._channel - 1
                if new_ch == 9:
                    new_ch = 8
                self._channel = max(0, new_ch)
                changed = True
            elif ch_p.collidepoint(pos):
                new_ch = self._channel + 1
                if new_ch == 9:
                    new_ch = 10
                self._channel = min(15, new_ch)
                changed = True
        # Drum mode: channel locked at 9, arrows ignored.

        if pr_m.collidepoint(pos):
            self._program = max(0, self._program - 1)
            changed = True
        elif pr_p.collidepoint(pos):
            self._program = min(127, self._program + 1)
            changed = True
        elif gr_m.collidepoint(pos) or gr_p.collidepoint(pos):
            grid_values = [v for v, _ in self._GRID_OPTIONS]
            idx = grid_values.index(self._quantize_grid)
            idx = (idx - 1) if gr_m.collidepoint(pos) else (idx + 1)
            self._quantize_grid = grid_values[max(0, min(len(grid_values) - 1, idx))]
        elif st_m.collidepoint(pos):
            self._quantize_strength = max(0, self._quantize_strength - 10)
        elif st_p.collidepoint(pos):
            self._quantize_strength = min(100, self._quantize_strength + 10)
        elif start_r.collidepoint(pos):
            return 'start'
        elif cancel_r.collidepoint(pos):
            return 'cancel'

        if changed and self._preview_cb:
            self._preview_cb(self._channel, self._program, self._is_drum)
        return 'consumed'

    def draw(self, screen, font, pal) -> None:
        if not self._visible:
            return
        r = self._rect()
        pygame.draw.rect(screen, pal['arm_bg'], r, border_radius=7)
        pygame.draw.rect(screen, pal['arm_border'], r, 1, border_radius=7)

        screen.blit(font.render('New Recording Pass', True, pal['arm_text']), (r.left + 8, r.top + 10))
        pygame.draw.line(screen, pal['arm_sep'], (r.left + 6, r.top + 28), (r.right - 6, r.top + 28))

        # ── Track name field ────────────────────────────────────────────
        screen.blit(font.render('Track Name', True, pal['arm_label']), (r.left + 8, r.top + 34))
        name_r = self._name_field_rect(r)
        bg = pal['arm_field_bg_focus'] if self._name.focused else pal['arm_field_bg']
        border = pal['arm_field_border_focus'] if self._name.focused else pal['arm_field_border']
        pygame.draw.rect(screen, bg, name_r, border_radius=4)
        pygame.draw.rect(screen, border, name_r, 1, border_radius=4)
        self._name.draw(screen, name_r, font, pal['arm_text'], pal['arm_cursor'])

        pygame.draw.line(screen, pal['arm_sep'], (r.left + 6, r.top + 80), (r.right - 6, r.top + 80))

        # ── Type toggle (icon-only buttons, centered) ───────────────────
        screen.blit(font.render('Type', True, pal['arm_label']), (r.left + 8, r.top + 84))
        mel_r, drm_r = self._toggle_rects(r)
        for btn_r, active, icon_fn in [
                (mel_r, not self._is_drum, _icon_keyboard_small),
                (drm_r, self._is_drum, _icon_drum_small)]:
            bg_c = pal['arm_toggle_bg_active'] if active else pal['arm_toggle_bg']
            border_c = pal['arm_toggle_border_active'] if active else pal['arm_toggle_border']
            pygame.draw.rect(screen, bg_c, btn_r, border_radius=5)
            pygame.draw.rect(screen, border_c, btn_r, 1, border_radius=5)
            icon_fn(screen, btn_r, pal, active)

        pygame.draw.line(screen, pal['arm_sep'], (r.left + 6, r.top + 128), (r.right - 6, r.top + 128))

        # ── Channel / instrument rows ────────────────────────────────────
        def _row(label, value_text, row_y, m_r, p_r, arrows_disabled=False):
            screen.blit(font.render(label, True, pal['arm_label']), (r.left + 36, row_y + 3))
            screen.blit(font.render(value_text, True, pal['arm_text']), (r.left + 36, row_y + 19))
            for btn_r, sym in [(m_r, '-'), (p_r, '+')]:
                bg_c = pal['arm_arrow_bg_disabled'] if arrows_disabled else pal['arm_arrow_bg']
                bdr_c = pal['arm_arrow_border_disabled'] if arrows_disabled else pal['arm_arrow_border']
                txt_c = pal['arm_arrow_fg_disabled'] if arrows_disabled else pal['arm_arrow_fg']
                pygame.draw.rect(screen, bg_c, btn_r, border_radius=4)
                pygame.draw.rect(screen, bdr_c, btn_r, 1, border_radius=4)
                s = font.render(sym, True, txt_c)
                screen.blit(s, s.get_rect(center=btn_r.center))

        ch_y, pr_y, gr_y, st_y = r.top + 132, r.top + 178, r.top + 224, r.top + 270

        if self._is_drum:
            ch_label = '10 (Drums)'
        elif self._channel in self._used_channels:
            trk_name = self._used_channels[self._channel]
            short = trk_name[:18] + '…' if len(trk_name) > 18 else trk_name
            ch_label = f'{self._channel + 1}  (used: {short})'
        else:
            ch_label = str(self._channel + 1)
        _row('Channel', ch_label, ch_y, *self._arrow_rects(ch_y), arrows_disabled=self._is_drum)

        if self._is_drum:
            inst, inst_label = drum_kit_name(self._program), 'Kit'
        else:
            inst, inst_label = gm_name(self._program), 'Instrument'
        _row(inst_label, f'{self._program}: {inst[:20]}{"…" if len(inst) > 20 else ""}',
             pr_y, *self._arrow_rects(pr_y))

        # Recording quantization -- Plan Part 3.2's "grid + strength" dial,
        # exposed here per the plan rather than only being a settings.json
        # value. 100% + a grid = hard-snap; 0% always leaves timing untouched
        # regardless of grid (see quantize.quantize_recorded_note).
        grid_label = dict(self._GRID_OPTIONS)[self._quantize_grid]
        _row('Quantize Grid', grid_label, gr_y, *self._arrow_rects(gr_y))
        _row('Quantize Strength', f'{self._quantize_strength}%', st_y, *self._arrow_rects(st_y))

        pygame.draw.line(screen, pal['arm_sep'],
                          (r.left + 6, r.bottom - self.BTN_H - 18), (r.right - 6, r.bottom - self.BTN_H - 18))

        start_r = pygame.Rect(r.left + 8, r.bottom - self.BTN_H - 8, self.BTN_W, self.BTN_H)
        cancel_r = pygame.Rect(r.right - 8 - self.BTN_W,
                                r.bottom - self.BTN_H - 8, self.BTN_W, self.BTN_H)

        pygame.draw.rect(screen, pal['arm_start_bg'], start_r, border_radius=5)
        pygame.draw.rect(screen, pal['arm_start_border'], start_r, 1, border_radius=5)
        s = font.render('Start', True, pal['arm_start_fg'])
        screen.blit(s, s.get_rect(center=start_r.center))

        pygame.draw.rect(screen, pal['arm_cancel_bg'], cancel_r, border_radius=5)
        pygame.draw.rect(screen, pal['arm_cancel_border'], cancel_r, 1, border_radius=5)
        s = font.render('Cancel', True, pal['arm_cancel_fg'])
        screen.blit(s, s.get_rect(center=cancel_r.center))


# ─── Dashboard ──────────────────────────────────────────────────────────────

class Dashboard:
    _BTN_W = 130
    _BTN_H = 42
    _RST_W = 26
    _BTN_X = 10

    def __init__(self, left_w: int, menu_h: int) -> None:
        self._lw = left_w
        self._mh = menu_h
        y0 = menu_h

        # +30 (not the old repo's +16) for the first button's top: the "MIDI VIS"
        # title above it is only 6px below pt, and small_font's rendered height
        # varies enough across systems/font-fallback that +16 let the two overlap
        # on some machines (reported: title text visibly overlapping "New File").
        self.btn_new = Button((self._BTN_X, y0 + 30, self._BTN_W, self._BTN_H), 'New File')
        self.btn_open = Button((self._BTN_X, y0 + 80, self._BTN_W, self._BTN_H), 'Open File')
        self.btn_play = Button((self._BTN_X, y0 + 164, 100, self._BTN_H), 'Play')
        self.btn_reset = Button((114, y0 + 164, self._RST_W, self._BTN_H), '')
        # Bars/Traditional view toggle -- deferred from Milestone 3 (traditional
        # notation didn't exist yet) to this milestone.
        self.btn_bars = Button((self._BTN_X, y0 + 248, self._BTN_W, self._BTN_H), 'Bars')
        self.btn_traditional = Button((self._BTN_X, y0 + 298, self._BTN_W, self._BTN_H), 'Traditional')
        self.btn_tracks = Button((self._BTN_X, y0 + 382, self._BTN_W, self._BTN_H), 'Tracks')
        # Record -- new group, one BTN_H (42px) gap below Tracks' bottom
        # (382+42=424), per the group-spacing convention the Milestone 4.5
        # Tracks-offset bugfix re-derived (see FullRewriteStatus.md).
        self.btn_record = Button((self._BTN_X, y0 + 466, self._BTN_W, self._BTN_H), 'Record')

        self.btn_practice = Button((self._BTN_X, y0 + 550, self._BTN_W, self._BTN_H), 'Practice')

        self.btn_practice.enabled = False
        self.btn_play.enabled = False
        self.btn_reset.enabled = False
        self.btn_bars.enabled = False
        self.btn_traditional.enabled = False
        self.btn_tracks.enabled = False
        self.btn_record.enabled = False
        self.btn_bars.selected = True

        self._all_buttons = (self.btn_new, self.btn_open, self.btn_play, self.btn_reset,
                              self.btn_bars, self.btn_traditional, self.btn_tracks, self.btn_record,
                              self.btn_practice)
        self._dropdown = _TrackDropdown(self.btn_tracks.rect, left_w)
        self._arm_panel = _RecordArmPanel(left_w, menu_h)
        self._font = None

    # ── Public state queries ────────────────────────────────────────────

    def dropdown_collidepoint(self, pos, tracks) -> bool:
        return self._dropdown.collidepoint(pos, tracks)

    @property
    def text_input_active(self) -> bool:
        '''True while the record-arm panel's track-name field has focus --
        main.py gates computer-keyboard piano input on this so typing a
        track name doesn't also trigger notes.
        '''
        return self._arm_panel.text_input_active

    def _enable_file_dependent_buttons(self) -> None:
        self.btn_play.enabled = True
        self.btn_reset.enabled = True
        self.btn_bars.enabled = True
        self.btn_traditional.enabled = True
        self.btn_tracks.enabled = True
        self.btn_record.enabled = True
        self.btn_practice.enabled = True

    # ── File operations ─────────────────────────────────────────────────

    def load_file(self, app, settings, path: str) -> bool:
        self._end_recording(app, settings)
        if app.load(path):
            cfg.add_recent_file(settings, path)
            self._enable_file_dependent_buttons()
            return True
        return False

    def open_file_dialog(self, app, settings) -> None:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes('-topmost', True)
        path = filedialog.askopenfilename(
            title='Open MIDI File', filetypes=[('MIDI Files', '*.mid *.midi'), ('All Files', '*.*')])
        root.destroy()
        if path:
            self.load_file(app, settings, path)

    def new_file_dialog(self, app, settings) -> None:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes('-topmost', True)
        path = filedialog.asksaveasfilename(
            title='New MIDI File', defaultextension='.mid',
            filetypes=[('MIDI Files', '*.mid'), ('All Files', '*.*')])
        root.destroy()
        if path:
            self._end_recording(app, settings)
            try:
                _create_empty_midi(path)
            except OSError as e:
                app.notify(f'Could not create {path}: {e.strerror or e}')
                return
            self.load_file(app, settings, path)

    # ── Main loop helpers ───────────────────────────────────────────────

    def update(self, mouse_pos, app) -> None:
        for btn in self._all_buttons:
            btn.update(mouse_pos)
        self.btn_record.enabled = app.loaded and app.recorder.state != RecordState.ARMED

    def handle_dropdown_event(self, event, app) -> bool:
        return self._dropdown.handle_event(event, app)

    def _end_recording(self, app, settings) -> None:
        '''Called once the user has settled on another file: a take in progress is
        saved into the current one first, an open arm panel is dismissed.
        '''
        if app.recorder.state == RecordState.RECORDING:
            self.stop_recording(app, settings)
        elif self._arm_panel.visible:
            app.restore_preview()
        self._arm_panel.hide()

    def stop_recording(self, app, settings) -> None:
        '''Stop an active recording, quantize + save, and reload. No-op if
        nothing is currently recording.
        '''
        if app.recorder.state != RecordState.RECORDING:
            return
        rec = settings.get('recording', {})
        grid = rec.get('quantize_grid', 0)
        strength = rec.get('quantize_strength', 0) / 100.0
        if app.stop_recording(grid, strength):
            self._enable_file_dependent_buttons()

    def toggle_play(self, app, settings) -> None:
        '''Play/Pause, or finish the take if recording.'''
        if app.recorder.state == RecordState.RECORDING:
            self.stop_recording(app, settings)
        elif app.playing:
            app.pause()
        else:
            app.play()

    def handle_arm_panel_event(self, event, app, settings) -> bool:
        '''The arm panel floats over the slots, so main.py offers it events before
        them; handle_panel_event also calls this for callers that don't.
        '''
        arm = self._arm_panel.handle_event(event, self._font)
        if arm == 'start':
            ch, prog = self._arm_panel.channel, self._arm_panel.program
            grid, strength = self._arm_panel.quantize_grid, self._arm_panel.quantize_strength
            t_name = self._arm_panel.track_name
            self._arm_panel.hide()
            if app.arm_recording(t_name, ch, prog):
                app.start_recording()
                rec = settings.setdefault('recording', {})
                rec['channel'], rec['program'] = ch, prog
                rec['quantize_grid'], rec['quantize_strength'] = grid, strength
                cfg.save(settings)
            else:
                app.restore_preview()
            return True
        if arm == 'cancel':
            app.discard_recording()
            self._arm_panel.hide()
            return True
        return arm == 'consumed'

    def handle_panel_event(self, event, app, settings, menu) -> bool:
        if self.handle_arm_panel_event(event, app, settings):
            return True

        if self.btn_new.clicked(event):
            self._dropdown.close()
            if menu:
                menu.close()
            self.new_file_dialog(app, settings)
            return True

        if self.btn_open.clicked(event):
            self._dropdown.close()
            if menu:
                menu.close()
            self.open_file_dialog(app, settings)
            return True

        if self.btn_play.clicked(event):
            self.toggle_play(app, settings)
            return True

        if self.btn_reset.clicked(event):
            app.seek(0.0)
            return True

        if self.btn_bars.clicked(event):
            app.view = 'bars'
            return True

        if self.btn_traditional.clicked(event):
            app.view = 'traditional'
            return True

        if self.btn_practice.clicked(event):
            app.set_practice_enabled(not app.practice.enabled)
            return True

        if self.btn_tracks.clicked(event):
            if menu:
                menu.close()
            self._dropdown.toggle(self.btn_tracks.enabled)
            return True

        if self.btn_record.clicked(event):
            if menu:
                menu.close()
            self._dropdown.close()
            if app.recorder.state == RecordState.RECORDING:
                self.stop_recording(app, settings)
            elif app.recorder.state == RecordState.IDLE and app.loaded:
                rec_cfg = settings.get('recording', {})
                used = {ch: name for tid, name in app.tracks.items()
                        for ch in app.track_channels.get(tid, set())}
                self._arm_panel.show(
                    f'Track {len(app.tracks) + 1}',
                    channel=rec_cfg.get('channel', 0), program=rec_cfg.get('program', 0),
                    preview_cb=app.preview_instrument, used_channels=used,
                    quantize_grid=rec_cfg.get('quantize_grid', 16),
                    quantize_strength=rec_cfg.get('quantize_strength', 100))
            return True

        return False

    # ── Drawing ──────────────────────────────────────────────────────────

    def draw(self, screen, fonts, app, win_h: int, settings: dict | None = None) -> None:
        pal = get_theme(settings or {})
        font = fonts.get('normal')
        small_font = fonts.get('small')
        self._font = font
        pt = self._mh

        pygame.draw.rect(screen, pal['panel_bg'], (0, pt, self._lw, win_h - pt))
        pygame.draw.line(screen, pal['panel_line'], (self._lw - 1, pt), (self._lw - 1, win_h))

        title = small_font.render('MIDI VIS', True, pal['title'])
        screen.blit(title, (self._lw // 2 - title.get_width() // 2, pt + 6))

        for dy in (154, 238, 372, 456, 540):
            pygame.draw.line(screen, pal['sep'], (10, pt + dy), (self._lw - 10, pt + dy))

        self.btn_play.text = 'Pause' if app.playing else 'Play'
        play_icon = _icon_pause if app.playing else _icon_play
        self.btn_bars.selected = (app.view == 'bars')
        self.btn_traditional.selected = (app.view == 'traditional')
        is_recording = app.recorder.state == RecordState.RECORDING
        self.btn_record.text = 'Stop Rec' if is_recording else 'Record'
        self.btn_record.selected = is_recording

        self.btn_new.draw(screen, font, pal, _icon_new)
        self.btn_open.draw(screen, font, pal, _icon_open)
        self.btn_play.draw(screen, font, pal, play_icon)
        self.btn_reset.draw(screen, font, pal, _icon_reset)
        self.btn_bars.draw(screen, font, pal)
        self.btn_traditional.draw(screen, font, pal)
        self.btn_tracks.draw(screen, font, pal, _icon_tracks)
        self.btn_record.draw(screen, font, pal, _icon_record)
        self.btn_practice.selected = app.practice.enabled
        self.btn_practice.draw(screen, font, pal, _icon_practice)

        if app.loaded:
            n_en, n_tot = len(app.enabled_tracks), len(app.tracks)
            hint = small_font.render(f'{n_en}/{n_tot} tracks', True, pal['hint'])
            screen.blit(hint, (self._lw // 2 - hint.get_width() // 2, self.btn_tracks.rect.bottom + 4))

        if is_recording:
            mins, secs = divmod(int(app.recorder.elapsed), 60)
            t_srf = small_font.render(f'{mins:02d}:{secs:02d}', True, pal['arm_record_dot'])
            screen.blit(t_srf, (self._lw // 2 - t_srf.get_width() // 2, self.btn_record.rect.bottom + 4))

        self._dropdown.draw(screen, app, font, pal)
        self._arm_panel.draw(screen, font, pal)
