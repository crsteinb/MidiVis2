'''On-screen drum pad grid slot (Plan Part 3.6) -- a fixed-height row of
clickable pads feeding the same `midivis.input.drum_pads.DrumPadInput` a
hardware pad controller's `drum_pads`-routed channel feeds (see
input/manager.py). Not the sheet view -- an additional togglable slot
(View > Slots), the same way the on-screen piano keyboard already is.

Reuses the keyboard/piano palette keys (key_bg/key_active/piano_white/
piano_border/piano_label) rather than adding a parallel set just for pads --
visually distinct enough via the grid layout and per-pad labels without
needing its own palette.
'''
from __future__ import annotations

import pygame

from midivis.render.slots.slot_base import SlotBase, draw_handle, HANDLE_W

PAD_H = 110
N_COLS = 8
N_ROWS = 2


class DrumPadSlot(SlotBase):
    fixed_height = PAD_H

    def __init__(self) -> None:
        super().__init__('drum_pads')
        self._pressed: int | None = None

    def _pads(self, app):
        mgr = getattr(app, 'input_manager', None)
        return mgr.drum_pads if mgr else None

    def _pad_rects(self, rect) -> list[pygame.Rect]:
        px = rect.x + HANDLE_W
        pw = rect.width - HANDLE_W
        cell_w = pw / N_COLS
        cell_h = rect.height / N_ROWS
        rects = []
        for i in range(N_COLS * N_ROWS):
            col, row = i % N_COLS, i // N_COLS
            rects.append(pygame.Rect(int(px + col * cell_w), int(rect.y + row * cell_h),
                                      int(cell_w) - 2, int(cell_h) - 2))
        return rects

    def hit_test(self, pos, rect) -> int | None:
        for i, r in enumerate(self._pad_rects(rect)):
            if r.collidepoint(pos):
                return i
        return None

    # ── Events ───────────────────────────────────────────────────────────

    def handle_event(self, event, rect, app) -> bool:
        pads = self._pads(app)
        if pads is None:
            return False

        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            if rect.collidepoint(event.pos):
                idx = self.hit_test(event.pos, rect)
                if idx is not None and idx < len(pads.pad_notes):
                    pads.pad_on(idx)
                    self._pressed = idx
                    return True

        elif event.type == pygame.MOUSEBUTTONUP and event.button == 1:
            if self._pressed is not None:
                pads.pad_off(self._pressed)
                self._pressed = None
                return True

        return False

    # ── Rendering ────────────────────────────────────────────────────────

    def draw(self, screen, rect, app, fonts, settings) -> None:
        pal = self.get_pal(settings)
        draw_handle(screen, rect.x, rect.y, rect.height, pal)
        pygame.draw.rect(screen, pal['key_bg'],
                          (rect.x + HANDLE_W, rect.y, rect.width - HANDLE_W, rect.height))

        pads = self._pads(app)
        active = getattr(app, 'drum_notes', set())
        font = fonts.get('small') if fonts else None

        for i, r in enumerate(self._pad_rects(rect)):
            has_note = pads is not None and i < len(pads.pad_notes)
            is_active = has_note and pads.pad_notes[i] in active
            color = pal['key_active'] if is_active else pal['piano_white']
            pygame.draw.rect(screen, color, r, border_radius=4)
            pygame.draw.rect(screen, pal['piano_border'], r, 1, border_radius=4)
            if font and has_note:
                label = pads.pad_label(i)
                short = label if len(label) <= 12 else label[:11] + '…'
                text_color = pal['key_marker_active'] if is_active else pal['piano_label']
                surf = font.render(short, True, text_color)
                screen.blit(surf, surf.get_rect(center=r.center))
