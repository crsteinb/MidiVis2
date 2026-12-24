'''Regression test: the bars (piano-roll) view showed nothing for notes
being played while actively recording -- only after stop_and_save + reload,
by which point the take was already committed to disk. Fixed by having
BarsSlot.draw() also render App._live_notes (currently-held notes, growing
rightward to the playhead) and App._live_note_events (already-released
notes from this recording pass), both in the `note_active` color.
'''
import os
import unittest

os.environ.setdefault('SDL_VIDEODRIVER', 'dummy')

import pygame

from midivis.render.slots.bars import BarsSlot
from midivis.render.theme import get_theme

pygame.init()


class _FakeApp:
    def __init__(self):
        self.bpm = 120.0
        self.time_sig = (4, 4)
        self.elapsed = 10.0
        self.note_events = []
        self.measure_times = []
        self.active_notes = set()
        self.sheet_zoom = 1.0
        self.bars_scroll = 0.0
        self._live_notes = {}
        self._live_note_events = []


class BarsLiveOverlayTest(unittest.TestCase):
    def setUp(self):
        # Re-set every test (not at module level): other test modules under
        # `unittest discover` also call pygame.display.set_mode() with
        # different sizes at import time, and whichever ran most recently
        # otherwise wins, leaving self.screen too small for this test's
        # pixel-scan coordinates.
        self.screen = pygame.display.set_mode((1200, 720))
        self.slot = BarsSlot()
        self.fonts = {'small': pygame.font.SysFont('segoeui', 11),
                      'measure_bars': pygame.font.SysFont('segoeui', 14)}
        self.pal = get_theme({'theme': 'dark'})
        self.rect = pygame.Rect(150, 24, 1050, 400)

    def _has_pixel(self, color):
        for x in range(self.rect.x + 56, self.rect.right, 2):
            for y in range(self.rect.y, self.rect.bottom, 3):
                if tuple(self.screen.get_at((x, y)))[:3] == color:
                    return True
        return False

    def test_a_released_live_note_draws_in_note_active_color(self):
        app = _FakeApp()
        app._live_note_events = [(9.8, 10.0, 64, 100)]   # ends exactly at the playhead
        self.screen.fill((0, 0, 0))
        self.slot.draw(self.screen, self.rect, app, self.fonts, {'theme': 'dark'})
        self.assertTrue(self._has_pixel(self.pal['note_active']))

    def test_a_still_held_live_note_draws_growing_to_the_playhead(self):
        app = _FakeApp()
        app._live_notes = {(67, 1): (9.7, 90)}   # started 0.3s ago, still held
        self.screen.fill((0, 0, 0))
        self.slot.draw(self.screen, self.rect, app, self.fonts, {'theme': 'dark'})
        self.assertTrue(self._has_pixel(self.pal['note_active']))

    def test_nothing_drawn_when_no_live_notes_present(self):
        app = _FakeApp()
        self.screen.fill((0, 0, 0))
        self.slot.draw(self.screen, self.rect, app, self.fonts, {'theme': 'dark'})
        self.assertFalse(self._has_pixel(self.pal['note_active']))

    def test_draw_does_not_require_the_live_note_attributes_to_exist(self):
        # Defensive getattr() fallback -- a bare/fake App without recording
        # support must not crash BarsSlot.draw().
        app = _FakeApp()
        del app._live_notes
        del app._live_note_events
        self.slot.draw(self.screen, self.rect, app, self.fonts, {'theme': 'dark'})


if __name__ == '__main__':
    unittest.main()
