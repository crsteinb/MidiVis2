import os
import unittest

os.environ.setdefault('SDL_VIDEODRIVER', 'dummy')

import pygame

from midivis.render.widgets.menu import ROW_H, MenuBar, MenuItem, TopMenu


class MenuClickThroughTest(unittest.TestCase):
    '''Menus overlap the timeline, so a click a menu hit or was dismissed by must
    be reported as consumed or it would also seek the song.
    '''

    def setUp(self):
        pygame.init()
        self.font = pygame.font.Font(None, 18)
        self.bar = MenuBar([TopMenu('m', 'Menu', lambda: [
            MenuItem('on', 'On'), MenuItem('off', 'Off', enabled=False),
            MenuItem('sub', 'Sub', submenu_fn=lambda: [MenuItem('x', 'X', enabled=False)])])])
        self.assertEqual(self.click(5, 5), 'consumed')   # opens it
        self.assertTrue(self.bar.is_open)

    def click(self, x, y):
        return self.bar.handle_event(
            pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=(x, y), button=1), self.font)

    def row(self, i):
        return self.bar.height + 2 + i * ROW_H + ROW_H // 2

    def test_enabled_item_returns_its_id(self):
        self.assertEqual(self.click(20, self.row(0)), 'on')

    def test_disabled_and_submenu_items_are_consumed_and_stay_open(self):
        for i in (1, 2):
            self.assertEqual(self.click(20, self.row(i)), 'consumed')
            self.assertTrue(self.bar.is_open)

    def test_disabled_submenu_item_is_consumed(self):
        self.bar.handle_event(pygame.event.Event(
            pygame.MOUSEMOTION, pos=(20, self.row(2)), rel=(0, 0), buttons=(0, 0, 0)), self.font)
        self.assertEqual(self.click(220, self.row(2)), 'consumed')

    def test_click_elsewhere_closes_and_is_consumed_once(self):
        self.assertEqual(self.click(600, 400), 'consumed')
        self.assertFalse(self.bar.is_open)
        self.assertIsNone(self.click(600, 400))


if __name__ == '__main__':
    unittest.main()
