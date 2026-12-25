import io
import os
import shutil
import tempfile
import unittest

os.environ.setdefault('SDL_VIDEODRIVER', 'dummy')

import mido
import pygame

from midivis import settings as cfg
from midivis.app import App
from midivis.audio.engine import PlayerStatus
from midivis.practice.hands import assign_hands, filter_notes, hand_of_track
from midivis.practice.scoring import TOLERANCE_S, ScoredPass
from midivis.practice.session import PracticeSession
from midivis.render.fonts import get_fonts
from midivis.render.slots import KeyboardSlot, PracticeSlot, SheetSlot, TimelineSlot
from midivis.render.widgets.mini_keyboard import FIRST_NOTE, LAST_NOTE, key_span
from tests.test_app import _StubEngine

pygame.init()
M = mido.Message

# 120 BPM, 4/4: a beat is 0.5s, a measure 2s.
BEAT = 480


def _notes(notes, channel=0):
    '''(start beat, note) -> a track of half-beat notes.'''
    events = sorted([(int(b * BEAT), 1, n) for b, n in notes]
                    + [(int(b * BEAT) + BEAT // 2, 0, n) for b, n in notes])
    track, tick = mido.MidiTrack(), 0
    for t, on, n in events:
        track.append(M('note_on' if on else 'note_off', note=n, channel=channel, time=t - tick))
        tick = t
    return track


def _song(path):
    '''4 measures. Right: C5 on every beat. Left: C3 on every other. Plus drums.'''
    mid = mido.MidiFile(type=1, ticks_per_beat=BEAT)
    for name, notes, ch in (('RH', [(b, 72) for b in range(16)], 0),
                            ('LH', [(b, 48) for b in range(0, 16, 2)], 0),
                            ('Kit', [(b, 36) for b in range(16)], 9)):
        track = _notes(notes, ch)
        track.insert(0, mido.MetaMessage('track_name', name=name))
        track.append(mido.MetaMessage('end_of_track', time=BEAT // 2))
        mid.tracks.append(track)
    mid.save(path)


def _sounding(data):
    mid = mido.MidiFile(file=io.BytesIO(data))
    return {m.note for t in mid.tracks for m in t if m.type == 'note_on'}


class HandsTest(unittest.TestCase):
    def test_track_names(self):
        for name, hand in (('RightHand', 'right'), ('Piano (Left)', 'left'), ('RH', 'right'),
                           ('Piano L.H.', 'left'), ('Piano_lh', 'left'),
                           ('Bright Acoustic Piano', None), ('Copyright', None),
                           ('Rhodes', None), ('Left and Right', None), ('', None)):
            with self.subTest(name=name):
                self.assertEqual(hand_of_track(name), hand)

    def test_unnamed_tracks_split_by_staff(self):
        hand_of = assign_hands({1: 'RH', 2: 'Piano'})
        self.assertEqual([hand_of(1, 40), hand_of(2, 40), hand_of(2, 60)],
                         ['right', 'left', 'right'])

    def test_filter_keeps_the_timing_of_what_is_left(self):
        mid = mido.MidiFile(type=0)
        mid.tracks.append(mido.MidiTrack([
            M('note_on', note=60, time=10), M('note_on', note=40, time=5),
            M('control_change', control=7, value=3, time=5),
            M('note_off', note=60, time=5), M('note_off', note=40, time=5),
            mido.MetaMessage('end_of_track', time=1)]))
        buf = io.BytesIO()
        mid.save(file=buf)
        out = mido.MidiFile(file=io.BytesIO(filter_notes(
            buf.getvalue(), lambda tid, note, drum: note != 60)))
        self.assertEqual([(m.type, m.time) for m in out.tracks[0]],
                         [('note_on', 15), ('control_change', 5), ('note_off', 10),
                          ('end_of_track', 1)])


class ScoredPassTest(unittest.TestCase):
    def test_hit_miss_and_wrong(self):
        p = ScoredPass.of([(1.0, 60), (2.0, 62), (3.0, 64)], 0.0, 10.0)
        self.assertTrue(p.press(1.05, 60))
        self.assertFalse(p.press(1.06, 60))   # already played
        self.assertFalse(p.press(2.0, 63))
        p.expire(2.0 + TOLERANCE_S + 0.01)
        self.assertFalse(p.press(2.2, 62))
        self.assertEqual([p.state(1.0, 60), p.state(2.0, 62), p.state(3.0, 64), p.state(1.0, 5)],
                         ['hit', 'missed', 'pending', None])
        self.assertEqual((p.score.hits, p.score.missed, p.score.percent), (1, 1, 50))
        self.assertAlmostEqual(p.score.mean_error_s, 0.05)

    def test_tolerance_and_error_are_in_real_time(self):
        p = ScoredPass.of([(1.0, 60)], 0.0, 10.0)
        self.assertFalse(p.press(1.1, 60, scale=0.5))   # 200ms late in real time
        self.assertTrue(p.press(0.95, 60, scale=0.5))
        self.assertAlmostEqual(p.score.mean_error_s, -0.1)

    def test_picks_the_nearest_repetition(self):
        p = ScoredPass.of([(1.0, 60), (1.2, 60)], 0.0, 10.0)
        self.assertTrue(p.press(1.13, 60))
        self.assertEqual((p.state(1.0, 60), p.state(1.2, 60)), ('pending', 'hit'))

    def test_note_doubled_in_two_tracks_is_one_press(self):
        p = ScoredPass.of([(1.0, 60), (1.001, 60)], 0.0, 10.0)
        self.assertTrue(p.press(1.0, 60))
        p.expire(5.0)
        self.assertEqual((p.state(1.0, 60), p.state(1.001, 60)), ('hit', 'hit'))
        self.assertEqual((p.score.hits, p.score.missed), (1, 0))


class PracticeTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, 'song.mid')
        _song(self.path)
        self.engine = _StubEngine()
        self.app = App(self.engine)
        self.assertTrue(self.app.load(self.path))
        self.practice = self.app.practice
        self.app.change_practice(enabled=True, count_in=False)

    def at(self, clock):
        self.engine.clock = clock
        self.app.update()

    def tap(self, clock, note):
        self.engine.clock = clock
        self.app.input_note_on(note)
        self.app.input_note_off(note)
        self.app.update()


class ScoringTest(PracticeTestCase):
    def test_play_along(self):
        self.app.change_practice(hand='right')
        self.app.play()
        self.at(0.0)
        self.tap(0.02, 72)
        self.tap(0.5, 71)     # wrong key
        self.at(0.7)          # so the one at 0.5 was missed
        score = self.practice.score
        self.assertEqual((score.hits, score.missed, score.wrong), (1, 1, 1))
        self.assertEqual(self.practice.note_state(0.0, 48), None)   # not this hand's

    def test_judged_against_what_is_heard(self):
        self.engine.latency = 0.2   # more than the tolerance
        self.app.play()
        self.at(0.0)
        self.tap(0.7, 72)   # the note at 0.5 is audible now
        self.assertEqual(self.practice.score.hits, 1)
        self.assertAlmostEqual(self.practice.score.mean_error_s, 0.0)

    def test_timing_offset_setting(self):
        self.practice.timing_offset_ms = 300
        self.app.play()
        self.at(0.0)
        self.tap(0.8, 72)
        self.assertAlmostEqual(self.practice.score.mean_error_s, 0.0)

    def test_nothing_is_scored_while_paused_or_switched_off(self):
        self.app.update()
        self.tap(0.0, 72)
        self.assertEqual((self.practice.score.hits, self.practice.feedback), (0, {}))
        self.app.set_practice_enabled(False)
        self.app.play()
        self.at(0.0)
        self.tap(0.0, 72)
        self.assertIsNone(self.practice.note_state(0.0, 72))

    def test_pause_and_resume_keeps_the_score_seeking_restarts_it(self):
        self.app.play()
        self.at(0.0)
        self.tap(0.01, 72)
        self.app.pause()
        self.app.play()
        self.assertEqual(self.practice.score.hits, 1)
        self.app.seek(2.0)
        self.assertEqual(self.practice.score.hits, 0)
        self.at(2.3)
        self.assertEqual(self.practice.score.missed, 2)   # not the ones before 2.0

    def test_score_stays_after_the_song_ends_until_it_is_played_again(self):
        self.app.play()
        self.at(0.0)
        self.tap(0.0, 72)
        self.at(7.9)
        self.engine.status = PlayerStatus.DONE
        self.app.update()
        self.assertFalse(self.app.playing)
        score = self.practice.score
        self.assertEqual((score.hits, score.missed), (1, 23))
        self.app.play()
        self.assertEqual(self.practice.score.hits, 0)

    def test_presses_during_a_count_in_are_not_mistakes(self):
        self.app.play()
        self.at(-1.0)
        self.tap(-0.9, 60)
        self.assertEqual(self.practice.score.wrong, 0)
        self.tap(-0.05, 72)   # slightly early for the first note
        self.assertEqual(self.practice.score.hits, 1)

    def test_feedback_for_held_keys(self):
        self.app.play()
        self.at(0.0)
        self.app.input_note_on(72)
        self.app.input_note_on(73)
        self.app.update()
        self.assertEqual(self.practice.feedback, {72: True, 73: False})


class LoopTest(PracticeTestCase):
    def setUp(self):
        super().setUp()
        self.app.change_practice(hand='right', looping=True, loop_first=1, loop_last=1)

    def test_engine_gets_the_loop_and_play_starts_inside_it(self):
        self.assertEqual(self.engine.loop, (2.0, 4.0))
        self.app.play()
        self.assertEqual(self.engine.clock, 2.0)

    def test_each_repeat_is_scored_separately(self):
        self.app.play()
        self.at(2.0)
        for t in (2.0, 2.5, 3.0):
            self.tap(t, 72)
        self.at(3.95)
        self.at(2.05)   # jumped back
        self.assertEqual(self.practice.pass_number, 2)
        self.assertEqual(self.practice.score.hits, 0)
        self.at(2.3)
        self.assertEqual((self.practice.last_score.hits, self.practice.last_score.missed), (3, 1))

    def test_first_note_of_the_repeat_played_early(self):
        self.app.play()
        self.at(3.9)
        self.tap(3.95, 72)
        self.assertEqual(self.practice.score.wrong, 0)
        self.at(2.02)
        self.assertEqual(self.practice.note_state(2.0, 72), 'hit')
        self.assertAlmostEqual(self.practice.score.mean_error_s, -0.05)

    def test_last_note_played_late_after_the_jump(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 's.mid')
            mid = mido.MidiFile(type=1, ticks_per_beat=BEAT)
            mid.tracks.append(_notes([(0, 60), (3.9, 64), (7, 60)]))   # 3.9 beats = 1.95s
            mid.save(path)
            self.app.load(path)
            self.app.change_practice(hand='both', looping=True, loop_first=0, loop_last=0)
            self.app.play()
            self.at(1.9)
            self.tap(0.03, 64)   # 80ms late, seen by update() only after the jump
            self.assertEqual((self.practice.pass_number, self.practice.score.wrong), (2, 0))
            self.at(0.2)
            self.assertEqual(self.practice.last_score.hits, 1)

    def test_highlighted_notes_follow_the_jump(self):
        self.app.play()
        self.at(3.9)
        self.assertEqual(self.app.active_notes, set())
        self.at(2.1)
        self.assertIn(72, self.app.active_notes)

    def test_seek_outside_while_playing_goes_to_the_start_of_the_loop(self):
        self.app.play()
        self.app.seek(6.0)
        self.assertEqual(self.engine.clock, 2.0)

    def test_engine_without_loops_is_looped_by_seeking(self):
        self.engine.practice_timing = False
        self.app.play()
        self.at(3.9)
        self.at(4.01)
        self.assertEqual(self.engine.clock, 2.0)
        self.assertTrue(self.app.playing)
        self.app.update()
        self.assertEqual(self.practice.pass_number, 2)

    def test_loop_to_the_very_end_restarts_when_the_engine_is_done(self):
        self.engine.practice_timing = False
        self.app.change_practice(loop_first=2, loop_last=99)
        self.app.play()
        self.at(7.9)
        self.engine.status = PlayerStatus.DONE
        self.app.update()
        self.assertTrue(self.app.playing)
        self.assertEqual(self.engine.clock, 4.0)

    def test_ends_push_each_other(self):
        self.app.change_practice(loop_first=3)
        self.assertEqual((self.practice.loop_first, self.practice.loop_last), (3, 3))
        self.app.change_practice(loop_last=1)
        self.assertEqual((self.practice.loop_first, self.practice.loop_last), (1, 1))
        self.app.change_practice(loop_last=50)
        self.assertEqual(self.practice.loop_last, 3)

    def test_recording_runs_straight_through(self):
        self.app.arm_recording('Take', channel=1, program=0)
        self.app.start_recording()
        self.assertIsNone(self.engine.loop)
        self.at(4.5)
        self.assertEqual(self.engine.clock, 4.5)
        self.assertFalse(self.app.change_practice(looping=False))
        self.app.discard_recording()
        self.assertEqual(self.engine.loop, (2.0, 4.0))

    def test_saved_take_keeps_the_loop(self):
        self.app.arm_recording('Take', channel=1, program=0)
        self.app.start_recording()
        self.app._on_record_note_on(60, 100, 1)
        self.app._on_record_note_off(60, 0, 1)
        self.assertTrue(self.app.stop_recording())
        self.assertEqual(self.engine.loop, (2.0, 4.0))

    def test_another_song_drops_the_loop(self):
        other = self.path + '2.mid'
        shutil.copy(self.path, other)
        self.app.load(other)
        self.assertIsNone(self.engine.loop)


class PlaybackTest(PracticeTestCase):
    def test_what_is_heard(self):
        for hand, playback, expected in (
                ('right', 'all', {72, 48, 36}), ('right', 'others', {48, 36}),
                ('right', 'mine', {72}), ('left', 'mine', {48}), ('both', 'others', {36})):
            with self.subTest(hand=hand, playback=playback):
                self.app.change_practice(hand=hand, playback=playback)
                self.assertEqual(_sounding(self.engine.loaded_bytes), expected)
        self.app.set_practice_enabled(False)
        self.assertEqual(_sounding(self.engine.loaded_bytes), {72, 48, 36})

    def test_reload_keeps_position_and_playback(self):
        self.app.seek(3.0)
        self.app.play()
        self.app.change_practice(hand='right', playback='others', tempo_percent=50)
        self.assertEqual((self.engine.clock, self.app.playing, self.engine.scale), (3.0, True, 0.5))

    def test_only_reloads_when_the_audio_changes(self):
        loads = self.engine.loads
        self.app.change_practice(hand='left', tempo_percent=60, looping=True)
        self.assertEqual(self.engine.loads, loads)

    def test_switching_tracks_off_mid_take_does_not_reload(self):
        self.app.change_practice(playback='others')
        self.app.arm_recording('Take', channel=1, program=0)
        self.app.start_recording()
        loads = self.engine.loads
        self.app.toggle_track(0)
        self.assertEqual((self.engine.loads, self.app.playing), (loads, True))
        self.app.discard_recording()
        self.assertEqual(self.engine.loads, loads + 1)

    def test_single_track(self):
        self.app.change_practice(track=1, playback='mine')
        self.assertEqual(_sounding(self.engine.loaded_bytes), {48})
        self.assertEqual(self.practice.tracks, {0: 'RH', 1: 'LH'})   # no drums

    def test_tempo_applies_only_in_practice_mode_and_survives_an_engine_swap(self):
        self.app.change_practice(tempo_percent=50)
        new = _StubEngine()
        self.app.set_engine(new)
        self.assertEqual(new.scale, 0.5)
        self.app.set_practice_enabled(False)
        self.assertEqual(new.scale, 1.0)
        self.app.set_practice_enabled(True)
        player = _StubEngine()
        player.practice_timing = False
        self.app.set_engine(player)
        self.assertEqual(self.app.tempo_scale, 1.0)

    def test_count_in_is_a_measure_of_beats(self):
        self.app.change_practice(count_in=True)
        self.app.seek(2.0)
        self.app.play()
        self.assertEqual(self.engine.count_in, [(2.0, True), (1.5, False), (1.0, False), (0.5, False)])
        self.app.pause()
        self.app.set_practice_enabled(False)
        self.app.play()
        self.assertFalse(self.engine.count_in)


class SettingsTest(unittest.TestCase):
    def test_round_trip_and_bad_values(self):
        s = PracticeSession()
        s.load_settings({'tempo_percent': 900, 'hand': 'foot', 'playback': 3})
        self.assertEqual((s.tempo_percent, s.hand, s.playback), (150, 'both', 'all'))
        s.configure(tempo_percent=70, hand='left', count_in=False)
        saved = {}
        s.save_settings(saved)
        self.assertEqual(saved.keys(), cfg._DEFAULTS['practice'].keys())
        other = PracticeSession()
        other.load_settings(saved)
        self.assertEqual((other.tempo_percent, other.hand, other.count_in), (70, 'left', False))


class PracticeSlotTest(PracticeTestCase):
    RECT = pygame.Rect(150, 24, 1050, 300)

    def setUp(self):
        super().setUp()
        self.screen = pygame.display.set_mode((1200, 720))
        self.slot = PracticeSlot()

    def click(self, cid, rect=None):
        buttons, _ = self.slot._layout(rect or self.RECT, self.app)
        pos = buttons[cid].rect.center
        self.assertTrue(self.slot.handle_event(
            pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=pos), rect or self.RECT, self.app))

    def test_controls(self):
        self.click('hand')
        self.click('track')
        self.click('playback')
        self.click('tempo-')
        self.click('count_in')
        p = self.practice
        self.assertEqual((p.hand, p.track, p.playback, p.tempo_percent, p.count_in),
                         ('right', 0, 'others', 95, True))
        self.app.seek(2.5)
        self.click('loop')
        self.assertEqual((p.looping, p.loop_first, p.loop_last), (True, 1, 3))
        self.click('last-')
        self.click('first+')
        self.assertEqual((p.loop_first, p.loop_last), (2, 2))

    def test_tempo_control_explains_itself_on_the_other_backend(self):
        self.engine.practice_timing = False
        self.click('tempo-')
        self.assertEqual(self.practice.tempo_percent, 100)
        self.assertIn('sequencer', self.app.notice)

    def test_controls_stay_inside_and_apart_at_any_width(self):
        for width in (490, 700, 1050, 2000):
            rect = pygame.Rect(150, 24, width, 300)
            buttons, highway = self.slot._layout(rect, self.app)
            rects = [b.rect for b in buttons.values()]
            for i, r in enumerate(rects):
                self.assertTrue(rect.contains(r))
                self.assertEqual(r.collidelist(rects[i + 1:]), -1)
                self.assertFalse(r.colliderect(highway))

    def test_every_view_draws_in_every_state(self):
        fonts = get_fonts()
        self.app.change_practice(looping=True, loop_first=0, loop_last=0)
        self.app.play()
        slots = [self.slot, SheetSlot(), KeyboardSlot(), TimelineSlot()]
        for theme in ('dark', 'light'):
            for clock in (-1.0, 0.0, 0.6, 1.9, 0.1):
                self.tap(clock, 72)
                self.app.input_note_on(73)
                for self.app.view in ('bars', 'traditional'):
                    for slot in slots:
                        for h in (20, 300):
                            slot.draw(self.screen, pygame.Rect(150, 24, 1050, h),
                                      self.app, fonts, {'theme': theme})
        app = App(engine=None)
        app.set_practice_enabled(True)
        self.slot.draw(self.screen, self.RECT, app, fonts, {})

    def test_highway_shows_the_loop_start_after_its_end(self):
        self.app.change_practice(looping=True, loop_first=0, loop_last=0)
        self.assertEqual(self.slot._sections(self.app, 1.0),
                         [(-float('inf'), 2.0, 0.0), (0.0, 2.0, 2.0), (0.0, 2.0, 4.0)])


class BarsScrollTest(PracticeTestCase):
    def test_opening_practice_shows_the_songs_notes_but_respects_the_user(self):
        self.app.set_practice_enabled(True)
        self.assertAlmostEqual(self.app.bars_scroll, 48 / 87)   # middle of C3..C5
        self.app.bars_scroll = 0.2
        self.app.set_practice_enabled(False)
        self.app.set_practice_enabled(True)
        self.assertEqual(self.app.bars_scroll, 0.2)


class HitNotesInNotationTest(PracticeTestCase):
    def test_engraved_notes_know_their_real_onsets(self):
        real = {(e[0], e[2]) for e in self.app.note_events}
        for n in self.app.engraving.notes:
            for onset, (note, _step, _acc) in zip(n.onsets_s, n.pitches, strict=True):
                self.assertIn((onset, note), real)


class KeySpanTest(unittest.TestCase):
    def test_matches_the_on_screen_keyboard(self):
        slot, rect = KeyboardSlot(), pygame.Rect(150, 0, 1050, 110)
        for note in range(FIRST_NOTE, LAST_NOTE + 1):
            x, w = key_span(note, rect.x + 12, rect.width - 12)
            self.assertEqual(slot.hit_test((x + w / 2, 5 if note % 12 in (1, 3, 6, 8, 10) else 100),
                                           rect), note)


if __name__ == '__main__':
    unittest.main()
