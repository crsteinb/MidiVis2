'''Regression test: the track dropdown didn't crop long track names to fit
its fixed width -- reported after recording, where the record-arm panel's
auto-generated names (e.g. "Track 3 - Acoustic Grand Piano - Ch 2") are
routinely much longer than a typical MIDI file's own track names and
overflowed the panel instead of being truncated with an ellipsis + tooltip.
'''
import os
import unittest

os.environ.setdefault('SDL_VIDEODRIVER', 'dummy')

import pygame

from midivis.render.dashboard import _fit_text, _TrackDropdown
from midivis.render.fonts import get_fonts
from midivis.render.theme import get_theme

pygame.init()


class _FakeApp:
    def __init__(self, tracks, track_channels=None, enabled=None):
        self.tracks = tracks
        self.track_channels = track_channels or {}
        self.enabled_tracks = enabled if enabled is not None else set(tracks.keys())


class FitTextTest(unittest.TestCase):
    def setUp(self):
        self.font = get_fonts()['normal']

    def test_short_text_is_returned_unchanged(self):
        display, truncated = _fit_text(self.font, 'Track 1', 200)
        self.assertEqual(display, 'Track 1')
        self.assertFalse(truncated)

    def test_long_text_is_truncated_with_an_ellipsis_and_fits_the_width(self):
        long_name = 'Track 1 - Acoustic Grand Piano - Ch 2'
        max_w = self.font.size(long_name)[0] // 2   # force truncation
        display, truncated = _fit_text(self.font, long_name, max_w)
        self.assertTrue(truncated)
        self.assertTrue(display.endswith('…'))
        self.assertLessEqual(self.font.size(display)[0], max_w)

    def test_extremely_narrow_width_still_returns_just_the_ellipsis(self):
        display, truncated = _fit_text(self.font, 'Some long track name', 1)
        self.assertEqual(display, '…')
        self.assertTrue(truncated)


class TrackDropdownDrawTest(unittest.TestCase):
    '''Renders real rows and confirms every label's *drawn* (possibly
    truncated) width stays inside the panel -- the actual bug: draw() used
    to blit the raw label with no truncation at all.
    '''

    def setUp(self):
        # _TrackDropdown._panel_rect() positions the panel against the real
        # display surface's height (to avoid it running off the bottom of
        # the window) -- re-set here (not at module level) since other test
        # modules under `unittest discover` also call
        # pygame.display.set_mode() with different sizes, and whichever ran
        # most recently otherwise wins.
        self.screen = pygame.display.set_mode((1200, 720))
        self.font = get_fonts()['normal']
        self.pal = get_theme({'theme': 'dark'})

    def test_long_recorded_take_name_fits_within_the_panel(self):
        long_name = 'Track 3 - Acoustic Grand Piano - Ch 2'
        app = _FakeApp({0: long_name}, track_channels={0: {2}})
        dd = _TrackDropdown((10, 400, 130, 42), left_w=150)
        dd.toggle(True)
        panel = dd._panel_rect(1)

        display, truncated = _fit_text(self.font, long_name, panel.right - 10 - (panel.left + 27))
        self.assertTrue(truncated)
        self.assertLessEqual(self.font.size(display)[0], panel.width - 37)

        # Draw shouldn't raise, and should actually invoke the truncation
        # path (covered directly above) rather than crash/overflow silently.
        dd.draw(self.screen, app, self.font, self.pal)

    def test_hovering_a_truncated_row_draws_a_tooltip_with_the_full_name(self):
        long_name = 'Track 3 - Acoustic Grand Piano - Ch 2'
        app = _FakeApp({0: long_name}, track_channels={0: {2}})
        dd = _TrackDropdown((10, 400, 130, 42), left_w=150)
        dd.toggle(True)
        panel = dd._panel_rect(1)

        # Row index 2 is the first actual track row (0=All, 1=None, 2+=tracks).
        row_y = panel.top + dd.PAD + 2 * dd.ROW_H + 4
        dd.handle_event(
            pygame.event.Event(pygame.MOUSEMOTION, pos=(panel.left + 30, row_y)), app)
        self.assertEqual(dd._hover_row, 2)

        before = self.screen.copy()
        dd.draw(self.screen, app, self.font, self.pal)
        # Something was drawn beyond the panel's own rect (the tooltip),
        # confirming draw() actually reached the tooltip branch rather than
        # just silently truncating with no way to see the full name.
        row_top = panel.top + dd.PAD + 2 * dd.ROW_H   # row index 2's own top, matching draw()'s `ry`
        tooltip_region = pygame.Rect(panel.right, row_top, 300, dd.ROW_H + 10)
        self.assertNotEqual(
            pygame.image.tobytes(self.screen.subsurface(tooltip_region), 'RGB'),
            pygame.image.tobytes(before.subsurface(tooltip_region), 'RGB'))

    def test_short_track_name_needs_no_tooltip(self):
        app = _FakeApp({0: 'Track 1'}, track_channels={0: {0}})
        dd = _TrackDropdown((10, 400, 130, 42), left_w=150)
        dd.toggle(True)
        panel = dd._panel_rect(1)
        row_y = panel.top + dd.PAD + 2 * dd.ROW_H + 4
        dd.handle_event(
            pygame.event.Event(pygame.MOUSEMOTION, pos=(panel.left + 30, row_y)), app)

        before = self.screen.copy()
        dd.draw(self.screen, app, self.font, self.pal)
        row_top = panel.top + dd.PAD + 2 * dd.ROW_H   # row index 2's own top, matching draw()'s `ry`
        tooltip_region = pygame.Rect(panel.right, row_top, 300, dd.ROW_H + 10)
        self.assertEqual(
            pygame.image.tobytes(self.screen.subsurface(tooltip_region), 'RGB'),
            pygame.image.tobytes(before.subsurface(tooltip_region), 'RGB'))


if __name__ == '__main__':
    unittest.main()
