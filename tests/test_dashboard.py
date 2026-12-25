'''Dashboard behaviour around recording, overlays and failures, with real App and
Recorder on temporary files.'''
import os
import shutil
import tempfile
import unittest
from unittest import mock

os.environ.setdefault('SDL_VIDEODRIVER', 'dummy')

import mido
import pygame

from midivis.app import App
from midivis.midi.recorder import RecordState
from midivis.render import dashboard as dashboard_mod
from midivis.render import toast
from midivis.render.dashboard import Dashboard
from midivis.render.fonts import get_fonts
from midivis.render.slots.timeline import TimelineSlot
from midivis.render.slots.traditional import TraditionalSlot
from midivis.render.theme import get_theme
from tests.test_app import _SAMPLE, _StubEngine


def _click(pos):
    return pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=pos, button=1)


class DashboardTest(unittest.TestCase):
    def setUp(self):
        pygame.init()
        self.screen = pygame.display.set_mode((1200, 720))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.path = os.path.join(tmp.name, 'song.mid')
        shutil.copy2(_SAMPLE, self.path)
        for name in ('save', 'add_recent_file'):   # never touch real settings
            patcher = mock.patch.object(dashboard_mod.cfg, name)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.app = App(_StubEngine())
        self.app.load(self.path)
        self.dash = Dashboard(left_w=150, menu_h=24)
        self.dash._enable_file_dependent_buttons()
        self.n_tracks = len(self.app.tracks)

    def record_a_note(self):
        self.app.arm_recording('Take', channel=1, program=0)
        self.app.start_recording()
        self.app._on_record_note_on(60, 100, 1)

    def tracks_on_disk(self):
        app = App(engine=None)
        app.load(self.path)
        return len(app.tracks)

    def click_button(self, button):
        return self.dash.handle_panel_event(_click(button.rect.center), self.app, {}, None)

    def test_cancelling_the_open_dialog_keeps_recording(self):
        self.record_a_note()
        with mock.patch.object(self.dash, 'open_file_dialog'), \
                mock.patch.object(self.dash, 'new_file_dialog'):   # as if cancelled
            self.click_button(self.dash.btn_open)
            self.click_button(self.dash.btn_new)
        self.assertEqual(self.app.recorder.state, RecordState.RECORDING)

    def test_opening_another_file_saves_the_take_first(self):
        self.record_a_note()
        other = os.path.join(self.dir, 'other.mid')
        shutil.copy2(_SAMPLE, other)
        self.dash.load_file(self.app, {}, other)
        self.assertEqual(self.app.midi_path, other)
        self.assertEqual(self.tracks_on_disk(), self.n_tracks + 1)

    def test_play_button_while_recording_finishes_the_take(self):
        self.record_a_note()
        self.click_button(self.dash.btn_play)
        self.assertEqual(self.app.recorder.state, RecordState.IDLE)
        self.assertEqual(self.tracks_on_disk(), self.n_tracks + 1)

    def test_new_file_in_an_unwritable_place_is_reported(self):
        bad = os.path.join(self.dir, 'missing', 'x.mid')
        with mock.patch('tkinter.Tk'), \
                mock.patch('tkinter.filedialog.asksaveasfilename', return_value=bad):
            self.dash.new_file_dialog(self.app, {})
        self.assertIn('x.mid', self.app.notice)
        self.assertEqual(self.app.midi_path, self.path)

    def test_tracks_button_closes_its_own_dropdown(self):
        for expected in (True, False):
            event = _click(self.dash.btn_tracks.rect.center)
            self.dash.handle_dropdown_event(event, self.app)
            self.dash.handle_panel_event(event, self.app, {}, None)
            self.assertEqual(self.dash._dropdown.open, expected)

    def test_arm_panel_claims_clicks_but_not_key_releases(self):
        self.click_button(self.dash.btn_record)
        panel = self.dash._arm_panel
        self.assertTrue(self.dash.handle_arm_panel_event(
            _click((panel._rect().centerx, panel._rect().top + 5)), self.app, {}))
        panel._name.focused = True
        self.assertFalse(self.dash.handle_arm_panel_event(
            pygame.event.Event(pygame.KEYUP, key=pygame.K_z), self.app, {}))

    def test_timeline_ignores_clicks_while_recording(self):
        self.record_a_note()
        TimelineSlot().handle_event(_click((600, 30)), pygame.Rect(150, 24, 1050, 30), self.app)
        self.assertTrue(self.app.playing)
        self.assertEqual(self.app.elapsed, 0.0)

    def test_notice_is_drawn(self):
        pal = get_theme({'theme': 'dark'})
        self.screen.fill((0, 0, 0))
        toast.draw(self.screen, get_fonts()['normal'], pal, self.app)
        self.assertEqual(self.screen.get_bounding_rect().size, (1200, 720))
        before = pygame.image.tobytes(self.screen, 'RGB')
        self.app.notify('Something went wrong ' * 20)
        toast.draw(self.screen, get_fonts()['normal'], pal, self.app)
        self.assertNotEqual(pygame.image.tobytes(self.screen, 'RGB'), before)


class TraditionalScrollRangeTest(unittest.TestCase):
    def test_a_very_high_note_can_be_scrolled_into_view(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'high.mid')
            mid = mido.MidiFile()
            mid.tracks.append(mido.MidiTrack([
                mido.Message('note_on', note=108), mido.Message('note_off', note=108, time=480)]))
            mid.save(path)
            app = App(engine=None)
            app.load(path)
        rect = pygame.Rect(150, 54, 1050, 300)
        virtual_h, _, has_scroll = TraditionalSlot()._scroll_info(rect, app)
        self.assertTrue(has_scroll)
        # C8 is 26 steps above E4, the treble staff's bottom line.
        from midivis.render.slots.traditional import LS
        self.assertGreater(virtual_h // 2, LS + 26 * LS // 2)


if __name__ == '__main__':
    unittest.main()
