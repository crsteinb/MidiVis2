import os
import shutil
import tempfile
import unittest
from unittest import mock

from midivis.app import App
from midivis.audio.engine import PlayerStatus
from midivis.midi.recorder import RecordState

_SAMPLE = os.path.join(os.path.dirname(__file__), '..', 'midiTracks', 'twinkle.mid')


class _StubEngine:
    '''Minimal AudioEngine stand-in — exercises App's delegation without touching
    real FluidSynth/hardware, which unit tests shouldn't depend on.
    '''

    backend_id = 'stub'

    def __init__(self):
        self.loaded_bytes = None
        self.tempo_map = None
        self.status = PlayerStatus.READY
        self.clock = 0.0
        self.seeks = []
        self.muted: dict[int, bool] = {}
        self.notes_on: list[tuple[int, int]] = []
        self.notes_off: list[tuple[int, int]] = []

    def load(self, midi_bytes, tempo_map):
        self.loaded_bytes = midi_bytes
        self.tempo_map = tempo_map
        self.status = PlayerStatus.READY
        self.clock = 0.0

    def play(self):
        self.status = PlayerStatus.PLAYING

    def pause(self):
        self.status = PlayerStatus.READY

    def stop(self):
        self.status = PlayerStatus.READY
        self.clock = 0.0

    def seek(self, seconds):
        self.seeks.append(seconds)
        self.clock = seconds

    def get_clock_seconds(self):
        return self.clock

    def get_status(self):
        return self.status

    def set_channel_muted(self, channel, muted):
        self.muted[channel] = muted

    def note_on(self, channel, note, velocity):
        self.notes_on.append((channel, note))

    def note_off(self, channel, note):
        self.notes_off.append((channel, note))

    def cc(self, channel, ctrl, value):
        pass

    def program_change(self, channel, program):
        pass

    def all_notes_off(self, channel):
        pass

    def shutdown(self):
        self.status = PlayerStatus.READY


class AppWithoutEngineTest(unittest.TestCase):
    '''Loading/inspecting metadata must not require a working audio engine — e.g.
    FluidSynth failed to initialize but the app should still show file info.
    '''

    def test_load_succeeds_and_elapsed_stays_zero(self):
        app = App(engine=None)
        self.assertTrue(app.load(_SAMPLE))
        self.assertTrue(app.loaded)
        self.assertEqual(app.title, 'twinkle.mid')
        self.assertGreater(app.total_dur, 0)
        self.assertEqual(app.elapsed, 0.0)
        self.assertFalse(app.playing)

    def test_play_pause_seek_are_no_ops(self):
        app = App(engine=None)
        app.load(_SAMPLE)
        app.play()
        app.pause()
        app.seek(5.0)
        self.assertFalse(app.playing)


class AppWithStubEngineTest(unittest.TestCase):
    def setUp(self):
        self.engine = _StubEngine()
        self.app = App(self.engine)
        self.app.load(_SAMPLE)

    def test_load_forwards_bytes_and_tempo_map(self):
        self.assertIsNotNone(self.engine.loaded_bytes)
        self.assertIs(self.engine.tempo_map, self.app.tempo_map)

    def test_play_pause_delegate_to_engine(self):
        self.app.play()
        self.assertTrue(self.app.playing)
        self.app.pause()
        self.assertFalse(self.app.playing)

    def test_seek_clamps_to_total_duration(self):
        self.app.seek(self.app.total_dur + 100)
        self.assertEqual(self.engine.seeks[-1], self.app.total_dur)

    def test_seek_clamps_negative_to_zero(self):
        self.app.seek(-5.0)
        self.assertEqual(self.engine.seeks[-1], 0.0)

    def test_set_engine_carries_over_playback_state(self):
        muted_track = next(iter(self.app.tracks))
        self.app.toggle_track(muted_track)
        self.app.seek(3.0)
        self.app.play()
        new = _StubEngine()
        self.app.set_engine(new)
        self.assertEqual(self.engine.status, PlayerStatus.READY)   # old one shut down
        self.assertIs(self.app.engine, new)
        self.assertEqual(new.loaded_bytes, self.engine.loaded_bytes)
        self.assertEqual(new.muted, self.engine.muted)
        self.assertEqual(self.app.elapsed, 3.0)
        self.assertTrue(self.app.playing)

    def test_set_engine_failure_keeps_the_old_engine_playing(self):
        self.app.play()
        new = _StubEngine()
        new.shutdown = mock.Mock()
        new.load = mock.Mock(side_effect=RuntimeError('broken'))
        with self.assertRaises(RuntimeError):
            self.app.set_engine(new)
        new.shutdown.assert_called_once()
        self.assertIs(self.app.engine, self.engine)
        self.assertTrue(self.app.playing)

    def test_play_from_just_short_of_the_end_restarts(self):
        self.engine.clock = self.app.total_dur - 1e-5   # rounded to a sample
        self.app.play()
        self.assertEqual(self.app.elapsed, 0.0)

    def test_set_engine_with_no_file_loaded(self):
        app = App(engine=None)
        new = _StubEngine()
        app.set_engine(new)
        self.assertIsNone(new.loaded_bytes)

    def test_update_resets_on_done(self):
        self.app.play()
        self.engine.status = PlayerStatus.DONE
        self.engine.clock = self.app.total_dur
        self.app.update()
        self.assertEqual(self.engine.get_status(), PlayerStatus.READY)
        self.assertEqual(self.app.elapsed, 0.0)

    def test_shutdown_clears_engine(self):
        self.app.shutdown()
        self.assertIsNone(self.app.engine)


class AppTrackListTest(unittest.TestCase):
    def setUp(self):
        self.engine = _StubEngine()
        self.app = App(self.engine)
        self.app.load(_SAMPLE)

    def test_load_populates_track_metadata(self):
        self.assertTrue(self.app.tracks)
        self.assertEqual(self.app.enabled_tracks, set(self.app.tracks.keys()))
        self.assertEqual(self.app.note_events, self.app._all_note_events)

    def test_toggle_track_filters_note_events_and_mutes_channels(self):
        track_id = next(iter(self.app.tracks))
        channels = self.app.track_channels.get(track_id, set())

        self.app.toggle_track(track_id)

        self.assertNotIn(track_id, self.app.enabled_tracks)
        self.assertTrue(all(e[4] != track_id for e in self.app.note_events))
        for ch in channels:
            # Muted unless another still-enabled track shares the channel.
            still_used = any(ch in self.app.track_channels.get(t, set())
                              for t in self.app.enabled_tracks)
            self.assertEqual(self.engine.muted.get(ch, False), not still_used)

        self.app.toggle_track(track_id)
        self.assertIn(track_id, self.app.enabled_tracks)
        for ch in channels:
            self.assertFalse(self.engine.muted.get(ch, True))

    def test_set_all_tracks_false_mutes_every_channel(self):
        self.app.set_all_tracks(False)
        self.assertEqual(self.app.enabled_tracks, set())
        self.assertEqual(self.app.note_events, [])
        all_channels = {ch for chs in self.app.track_channels.values() for ch in chs}
        for ch in all_channels:
            self.assertTrue(self.engine.muted.get(ch, False))


class AppSeekPreviewTest(unittest.TestCase):
    def setUp(self):
        self.engine = _StubEngine()
        self.app = App(self.engine)
        self.app.load(_SAMPLE)

    def test_seek_preview_does_not_touch_engine(self):
        self.app.seek_preview(1.0)
        self.assertEqual(self.app.elapsed, 1.0)
        self.assertEqual(self.engine.seeks, [])

    def test_seek_commits_preview_and_clears_it(self):
        self.app.seek_preview(1.0)
        self.app.seek(2.0)
        self.assertEqual(self.engine.seeks[-1], 2.0)
        self.assertEqual(self.app.elapsed, 2.0)   # now reads engine.clock, not the preview


class AppKeyboardPassthroughTest(unittest.TestCase):
    def test_kb_note_on_off_bypass_player_and_track_kb_notes(self):
        engine = _StubEngine()
        app = App(engine)
        app.kb_note_on(60)
        self.assertIn(60, app.kb_notes)
        self.assertIn((0, 60), engine.notes_on)
        app.kb_note_off(60)
        self.assertNotIn(60, app.kb_notes)
        self.assertIn((0, 60), engine.notes_off)


class AppRecordingTest(unittest.TestCase):
    '''Recorder integration -- arm/start/discard/stop_recording delegate
    correctly and update() extends total_dur/measure_times instead of
    resetting to 0 while a recording is in progress past the file's end
    (CLAUDE.md-documented behavior carried forward from the old app).
    '''

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmpdir.name, 'twinkle.mid')
        shutil.copy2(_SAMPLE, self.path)
        self.engine = _StubEngine()
        self.app = App(self.engine)
        self.app.load(self.path)

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_arm_start_discard_round_trip_leaves_no_work_file(self):
        self.assertTrue(self.app.arm_recording('Take 1', channel=1, program=0))
        self.assertEqual(self.app.recorder.state, RecordState.ARMED)
        self.app.start_recording()
        self.assertEqual(self.app.recorder.state, RecordState.RECORDING)
        self.assertTrue(self.engine.status == PlayerStatus.PLAYING)   # auto-started playback
        self.app.discard_recording()
        self.assertEqual(self.app.recorder.state, RecordState.IDLE)
        self.assertFalse(os.path.isfile(self.path + '.work'))

    def test_arm_fails_when_nothing_loaded(self):
        app = App(self.engine)
        self.assertFalse(app.arm_recording('Take 1', channel=0, program=0))

    def test_stop_recording_saves_and_reloads_with_new_track(self):
        n_tracks_before = len(self.app.tracks)
        self.app.arm_recording('My Take', channel=1, program=0)
        self.app.start_recording()
        self.app._on_record_note_on(60, 100, 1)
        self.app._on_record_note_off(60, 0, 1)
        self.assertTrue(self.app.stop_recording())
        self.assertEqual(self.app.recorder.state, RecordState.IDLE)
        self.assertEqual(len(self.app.tracks), n_tracks_before + 1)

    def test_update_extends_total_dur_instead_of_resetting_while_recording(self):
        self.app.arm_recording('Take 1', channel=1, program=0)
        self.app.start_recording()
        original_total_dur = self.app.total_dur
        self.engine.status = PlayerStatus.DONE
        self.engine.clock = original_total_dur
        self.app.update()
        self.assertGreater(self.app.total_dur, original_total_dur)
        self.assertEqual(self.engine.status, PlayerStatus.DONE)   # not reset to READY
        self.app.discard_recording()

    def test_input_note_on_off_bypass_player_and_track_input_notes(self):
        self.app.input_note_on(60)
        self.assertIn(60, self.app.input_notes)
        self.assertIn((0, 60), self.engine.notes_on)
        self.app.input_note_off(60)
        self.assertNotIn(60, self.app.input_notes)

    def test_drum_note_on_off_use_the_drum_channel(self):
        self.app.drum_note_on(38)
        self.assertIn(38, self.app.drum_notes)
        self.assertIn((9, 38), self.engine.notes_on)
        self.app.drum_note_off(38)
        self.assertNotIn(38, self.app.drum_notes)

    def test_preview_instrument_updates_display_name_and_restore_resets_it(self):
        self.app.preview_instrument(channel=1, program=40, is_drum=False)
        self.assertIn('Violin', self.app._rec_preview_name)
        self.app.restore_preview()
        self.assertNotIn('Violin', self.app._rec_preview_name)

    def test_live_note_overlay_tracks_held_and_released_notes_in_elapsed_seconds(self):
        # Regression: the bars view showed nothing while actively recording
        # (only after stop_and_save + reload) -- App._live_notes/
        # _live_note_events are what the bars view now draws from live.
        self.app.arm_recording('Take', channel=1, program=0)
        self.app.start_recording()
        self.engine.clock = 10.0

        self.app._on_record_note_on(64, 100, 1)
        self.assertEqual(self.app._live_notes, {(64, 1): (10.0, 100)})
        self.assertEqual(self.app._live_note_events, [])

        self.engine.clock = 10.4
        self.app._on_record_note_off(64, 0, 1)
        self.assertEqual(self.app._live_notes, {})
        self.assertEqual(self.app._live_note_events, [(10.0, 10.4, 64, 100)])
        self.app.discard_recording()

    def test_arm_recording_clears_any_leftover_live_notes_from_a_prior_pass(self):
        self.app._live_notes = {(60, 0): (1.0, 100)}
        self.app._live_note_events = [(0.0, 1.0, 60, 100)]
        self.app.arm_recording('Take', channel=1, program=0)
        self.assertEqual(self.app._live_notes, {})
        self.assertEqual(self.app._live_note_events, [])
        self.app.discard_recording()

    def test_discard_recording_clears_live_notes(self):
        self.app.arm_recording('Take', channel=1, program=0)
        self.app.start_recording()
        self.app._on_record_note_on(64, 100, 1)
        self.app.discard_recording()
        self.assertEqual(self.app._live_notes, {})
        self.assertEqual(self.app._live_note_events, [])

    def test_loading_a_file_clears_any_leftover_live_notes(self):
        self.app._live_notes = {(60, 0): (1.0, 100)}
        self.app._live_note_events = [(0.0, 1.0, 60, 100)]
        self.app.load(self.path)
        self.assertEqual(self.app._live_notes, {})
        self.assertEqual(self.app._live_note_events, [])


class ActiveNotesOverlapTest(unittest.TestCase):
    '''A single track can legitimately retrigger the same pitch before its
    previous sounding ends -- midi/load.py's FIFO-per-(note,channel,track)
    pairing produces two overlapping or back-to-back NoteEvents for the same
    note in that case. active_notes must track *open instance count* per
    note, not just "is this note on at all", or one instance's note-off
    incorrectly clears a still-sounding second instance (reported by the
    user on a real file: bars-view/keyboard highlighting dropping early, or
    persisting past where a note's own bar ends).
    '''

    def _app(self):
        return App(engine=None)

    def test_overlapping_same_pitch_stays_active_until_the_last_release(self):
        app = self._app()
        # on(inst1), on(inst2) -- retriggered before inst1 released, off(inst1), off(inst2)
        app._apply_event(0, 60)
        app._apply_event(0, 60)
        self.assertIn(60, app.active_notes)
        app._apply_event(1, 60)   # inst1 releases -- inst2 is still sounding
        self.assertIn(60, app.active_notes, 'note must stay active while a second instance is still open')
        app._apply_event(1, 60)   # inst2 releases -- now truly done
        self.assertNotIn(60, app.active_notes)

    def test_back_to_back_same_pitch_never_flickers_inactive(self):
        app = self._app()
        app._apply_event(0, 60)
        app._apply_event(1, 60)
        app._apply_event(0, 60)   # retriggered immediately
        self.assertIn(60, app.active_notes)
        app._apply_event(1, 60)
        self.assertNotIn(60, app.active_notes)

    def test_unrelated_notes_are_unaffected_by_the_counter(self):
        app = self._app()
        app._apply_event(0, 60)
        app._apply_event(0, 64)
        app._apply_event(1, 60)
        self.assertNotIn(60, app.active_notes)
        self.assertIn(64, app.active_notes)

    def test_reset_playback_clears_the_instance_counts(self):
        app = self._app()
        app._apply_event(0, 60)
        app._apply_event(0, 60)
        app._reset_playback()
        self.assertEqual(app.active_notes, set())
        self.assertEqual(app._active_note_counts, {})


if __name__ == '__main__':
    unittest.main()
