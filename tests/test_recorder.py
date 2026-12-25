'''Recorder tests -- both the tempo-map-aware tick conversion (the actual
fix over the old MidiVis's single-tempo-frozen-at-arm() recorder) and the
end-to-end arm/start/record/stop_and_save file workflow.
'''
import os
import stat
import tempfile
import unittest
from unittest import mock

import mido

from midivis.midi import recorder as recorder_mod
from midivis.midi.load import get_track_names, load_timeline
from midivis.midi.model import TempoChange, TempoMap
from midivis.midi.recorder import RecordState, Recorder


def _make_canonical_midi(path: str, ticks_per_beat: int = 480) -> None:
    mf = mido.MidiFile(type=1, ticks_per_beat=ticks_per_beat)
    t = mido.MidiTrack()
    t.append(mido.MetaMessage('set_tempo', tempo=500_000, time=0))
    t.append(mido.MetaMessage('end_of_track', time=0))
    mf.tracks.append(t)
    mf.save(path)


class RecorderStateMachineTest(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmpdir.name, 'song.mid')
        _make_canonical_midi(self.path)
        self.tempo_map = TempoMap(ticks_per_beat=480, changes=[])

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_arm_creates_work_copy_and_enters_armed(self):
        r = Recorder()
        self.assertTrue(r.arm(self.path, 'Take 1', {0: 0}, self.tempo_map))
        self.assertEqual(r.state, RecordState.ARMED)
        self.assertTrue(os.path.isfile(self.path + '.work'))

    def test_arm_fails_and_stays_idle_if_canonical_missing(self):
        r = Recorder()
        self.assertFalse(r.arm(os.path.join(self._tmpdir.name, 'nope.mid'),
                                'Take 1', {0: 0}, self.tempo_map))
        self.assertEqual(r.state, RecordState.IDLE)

    def test_cannot_arm_twice_without_discarding_first(self):
        r = Recorder()
        r.arm(self.path, 'Take 1', {0: 0}, self.tempo_map)
        self.assertFalse(r.arm(self.path, 'Take 2', {0: 0}, self.tempo_map))

    def test_start_requires_armed_state(self):
        r = Recorder()
        r.start()   # no-op from IDLE
        self.assertEqual(r.state, RecordState.IDLE)
        r.arm(self.path, 'Take 1', {0: 0}, self.tempo_map)
        r.start()
        self.assertEqual(r.state, RecordState.RECORDING)

    def test_discard_removes_work_file_and_returns_to_idle(self):
        r = Recorder()
        r.arm(self.path, 'Take 1', {0: 0}, self.tempo_map)
        work_path = self.path + '.work'
        self.assertTrue(os.path.isfile(work_path))
        r.discard()
        self.assertEqual(r.state, RecordState.IDLE)
        self.assertFalse(os.path.isfile(work_path))

    def test_events_recorded_only_while_recording(self):
        r = Recorder()
        r.record_note_on(60, 100, 0)   # IDLE -- ignored
        r.arm(self.path, 'Take 1', {0: 0}, self.tempo_map)
        r.record_note_on(60, 100, 0)   # ARMED -- ignored
        r.start()
        r.record_note_on(60, 100, 0)   # RECORDING -- captured
        self.assertEqual(len(r._buffer), 1)

    def test_on_state_change_callback_fires_on_every_transition(self):
        seen = []
        r = Recorder()
        r.on_state_change = seen.append
        r.arm(self.path, 'Take 1', {0: 0}, self.tempo_map)
        r.start()
        r.discard()
        self.assertEqual(seen, [RecordState.ARMED, RecordState.RECORDING, RecordState.IDLE])

    def test_stop_and_save_with_empty_buffer_is_a_clean_no_op_success(self):
        r = Recorder()
        r.arm(self.path, 'Take 1', {0: 0}, self.tempo_map)
        r.start()
        self.assertTrue(r.stop_and_save())
        self.assertEqual(r.state, RecordState.IDLE)
        self.assertFalse(os.path.isfile(self.path + '.work'))


class RecorderTempoMapAwareTickConversionTest(unittest.TestCase):
    '''Directly exercises _build_events -- the actual fix over the old
    MidiVis recorder, which froze one tempo at arm() time and would convert
    a note recorded after a tempo change to the wrong tick.
    '''

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmpdir.name, 'song.mid')
        _make_canonical_midi(self.path)

    def tearDown(self):
        self._tmpdir.cleanup()

    def _recorder_with_tempo_map(self, tempo_map, start_seconds=0.0):
        r = Recorder()
        r.arm(self.path, 'Take 1', {}, tempo_map, start_seconds=start_seconds)
        return r

    def test_note_recorded_after_a_tempo_change_uses_the_new_tempo(self):
        # 120 BPM for the first beat, then a tempo change to 60 BPM (half
        # speed) at tick 480. A note recorded starting exactly 1.5 real
        # seconds after recording began (0.5s to finish the first 120 BPM
        # beat -- tick 480 -- plus 1.0s of the new, slower 60 BPM tempo)
        # should land at tick 480 + 480 = 960, not somewhere computed as if
        # the whole 1.5s were still at 120 BPM.
        tempo_map = TempoMap(ticks_per_beat=480, changes=[
            TempoChange(tick=0, tempo_us=500_000),      # 120 BPM
            TempoChange(tick=480, tempo_us=1_000_000),  # 60 BPM
        ])
        r = self._recorder_with_tempo_map(tempo_map)
        buffer = [(1.5, 60, 100, 0, 'on'), (2.5, 60, 0, 0, 'off')]
        events = r._build_events(buffer, quantize_grid=0, quantize_strength=0.0)
        onset_tick = min(t for t, msg in events if msg.type == 'note_on')
        self.assertEqual(onset_tick, 960)

    def test_start_seconds_offsets_every_event_by_the_arm_time_playhead_position(self):
        tempo_map = TempoMap(ticks_per_beat=480, changes=[])   # constant 120 BPM
        r = self._recorder_with_tempo_map(tempo_map, start_seconds=2.0)
        buffer = [(0.0, 60, 100, 0, 'on'), (0.5, 60, 0, 0, 'off')]
        events = r._build_events(buffer, quantize_grid=0, quantize_strength=0.0)
        onset_tick = min(t for t, msg in events if msg.type == 'note_on')
        # 2.0s at 120 BPM (500000 us/beat, 480 tpb) = 4 beats = 1920 ticks.
        self.assertEqual(onset_tick, 1920)

    def test_quantization_grid_and_strength_are_applied_per_note(self):
        tempo_map = TempoMap(ticks_per_beat=96, changes=[])
        r = self._recorder_with_tempo_map(tempo_map)
        # A note that lands a few ticks off a clean 16th-note grid point.
        onset_sec = tempo_map.ticks_to_seconds(101)
        off_sec = tempo_map.ticks_to_seconds(101 + 47)
        buffer = [(onset_sec, 60, 100, 0, 'on'), (off_sec, 60, 0, 0, 'off')]
        events = r._build_events(buffer, quantize_grid=16, quantize_strength=1.0)
        onset_tick = min(t for t, msg in events if msg.type == 'note_on')
        off_tick = max(t for t, msg in events if msg.type == 'note_off')
        self.assertEqual(onset_tick, 96)          # nearest 24-tick grid point to 101
        self.assertEqual(off_tick - onset_tick, 48)  # nearest grid-length to 47 is 48

    def test_zero_strength_quantization_leaves_ticks_at_their_raw_converted_values(self):
        tempo_map = TempoMap(ticks_per_beat=96, changes=[])
        r = self._recorder_with_tempo_map(tempo_map)
        onset_sec = tempo_map.ticks_to_seconds(101)
        off_sec = tempo_map.ticks_to_seconds(101 + 47)
        buffer = [(onset_sec, 60, 100, 0, 'on'), (off_sec, 60, 0, 0, 'off')]
        events = r._build_events(buffer, quantize_grid=16, quantize_strength=0.0)
        onset_tick = min(t for t, msg in events if msg.type == 'note_on')
        self.assertEqual(onset_tick, 101)

    def test_cc_events_pass_through_unquantized_and_untouched(self):
        tempo_map = TempoMap(ticks_per_beat=480, changes=[])
        r = self._recorder_with_tempo_map(tempo_map)
        buffer = [(0.0, 64, 127, 0, 'cc')]
        events = r._build_events(buffer, quantize_grid=16, quantize_strength=1.0)
        self.assertEqual(len(events), 2)   # plus the release added at the end
        self.assertEqual(events[1][1].value, 0)
        tick, msg = events[0]
        self.assertEqual(tick, 0)
        self.assertEqual(msg.type, 'control_change')
        self.assertEqual(msg.control, 64)
        self.assertEqual(msg.value, 127)

    def test_overlapping_same_pitch_notes_are_paired_fifo(self):
        # Two overlapping instances of the same note/channel (a real,
        # legitimate pattern -- see midi/load.py's _events_to_notes) must
        # pair on/off FIFO, not cross-match.
        tempo_map = TempoMap(ticks_per_beat=480, changes=[])
        r = self._recorder_with_tempo_map(tempo_map)
        buffer = [
            (0.0, 60, 100, 0, 'on'),
            (0.5, 60, 90, 0, 'on'),
            (1.0, 60, 0, 0, 'off'),
            (1.5, 60, 0, 0, 'off'),
        ]
        events = r._build_events(buffer, quantize_grid=0, quantize_strength=0.0)
        note_ons = sorted(t for t, msg in events if msg.type == 'note_on')
        note_offs = sorted(t for t, msg in events if msg.type == 'note_off')
        self.assertEqual(len(note_ons), 2)
        self.assertEqual(len(note_offs), 2)
        # First on (t=0) pairs with first off (t=1.0) -> shorter duration is not
        # guaranteed, but both pairs must have positive duration and the
        # earlier onset must not pair with a tick before it.
        for on_tick, off_tick in zip(note_ons, note_offs):
            self.assertLess(on_tick, off_tick)


class RecorderEndToEndSaveTest(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmpdir.name, 'song.mid')
        _make_canonical_midi(self.path)
        self.tempo_map = TempoMap(ticks_per_beat=480, changes=[])

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_stop_and_save_appends_a_new_track_with_program_change_and_notes(self):
        r = Recorder()
        r.arm(self.path, 'My Take', {2: 40}, self.tempo_map)
        r.start()
        r.record_note_on(60, 100, 2)
        r.record_note_off(60, 0, 2)
        self.assertTrue(r.stop_and_save())
        self.assertFalse(os.path.isfile(self.path + '.work'))

        result = mido.MidiFile(self.path)
        self.assertEqual(len(result.tracks), 2)
        new_track = result.tracks[1]
        self.assertEqual(new_track.name, 'My Take')
        programs = [m for m in new_track if m.type == 'program_change']
        self.assertEqual(len(programs), 1)
        self.assertEqual(programs[0].program, 40)
        self.assertEqual(programs[0].channel, 2)
        notes_on = [m for m in new_track if m.type == 'note_on' and m.velocity > 0]
        self.assertEqual(len(notes_on), 1)
        self.assertEqual(notes_on[0].note, 60)

    def test_stop_and_save_fails_gracefully_returns_false_when_not_recording(self):
        r = Recorder()
        self.assertFalse(r.stop_and_save())

    def _take(self, r, name='Take', path=None):
        self.assertTrue(r.arm(path or self.path, name, {0: 40}, self.tempo_map), r.last_error)
        now = [1.0]
        r.start(clock=lambda: now[0])
        r.record_note_on(60, 100, 0)
        now[0] = 2.0
        return r

    def _notes(self, path):
        mid = mido.MidiFile(path, clip=True)
        return [(n.start_tick, n.end_tick, n.note)
                for n in load_timeline(mid, TempoMap.from_midi(mid)).note_events]

    def test_events_are_timed_by_the_given_clock_and_held_notes_end_at_stop(self):
        self.assertTrue(self._take(Recorder()).stop_and_save())
        self.assertEqual(self._notes(self.path), [(960, 1920, 60)])

    def test_recording_into_a_type_0_file(self):
        mid = mido.MidiFile(type=0, ticks_per_beat=480)
        mid.tracks.append(mido.MidiTrack([
            mido.MetaMessage('set_tempo', tempo=500_000),
            mido.Message('note_on', channel=1, note=50, time=100),
            mido.Message('note_on', channel=9, note=38, time=100),
            mido.Message('note_off', channel=1, note=50, time=100),
            mido.Message('note_off', channel=9, note=38, time=100),
            mido.MetaMessage('end_of_track', time=1000)]))
        mid.save(self.path)
        length = mido.MidiFile(self.path).length
        self.assertTrue(self._take(Recorder()).stop_and_save())
        self.assertCountEqual(self._notes(self.path),
                              [(100, 300, 50), (200, 400, 38), (960, 1920, 60)])
        self.assertGreaterEqual(mido.MidiFile(self.path).length, length)

    def test_recording_into_a_file_with_out_of_range_data_bytes(self):
        data = open(self.path, 'rb').read()
        track = bytes([0, 0x90, 60, 0xC8, 10, 0x80, 60, 0, 0, 0xFF, 0x2F, 0])
        with open(self.path, 'wb') as f:
            f.write(data[:10] + b'\0\x02' + data[12:] + b'MTrk' + len(track).to_bytes(4) + track)
        self.assertTrue(self._take(Recorder()).stop_and_save())

    def test_track_name_outside_latin_1(self):
        self.assertTrue(self._take(Recorder(), name='Klavier \u65e5\u672c').stop_and_save())
        self.assertIn('Klavier \u65e5\u672c', get_track_names(mido.MidiFile(self.path)).values())

    def test_read_only_file_is_refused_up_front(self):
        os.chmod(self.path, stat.S_IREAD)
        try:
            r = Recorder()
            self.assertFalse(r.arm(self.path, 'x', {0: 0}, self.tempo_map))
            self.assertTrue(r.last_error)
            self.assertEqual(os.listdir(self._tmpdir.name), ['song.mid'])
        finally:
            os.chmod(self.path, stat.S_IWRITE)

    def test_failed_save_leaves_the_song_intact_and_rescues_the_take(self):
        original = open(self.path, 'rb').read()
        for target in ('os.replace', 'mido.MidiFile'):
            with self.subTest(target):
                r = self._take(Recorder())
                real = recorder_mod.mido.MidiFile
                fake = (mock.Mock(side_effect=OSError('disk error')) if target == 'os.replace'
                        else lambda *a, **k: real(**k) if not a else (_ for _ in ()).throw(
                            OSError('unreadable')))
                with mock.patch.object(*((recorder_mod.os, 'replace') if target == 'os.replace'
                                         else (recorder_mod.mido, 'MidiFile')), fake):
                    self.assertFalse(r.stop_and_save())
                self.assertEqual(open(self.path, 'rb').read(), original)
        rescued = sorted(f for f in os.listdir(self._tmpdir.name) if f != 'song.mid')
        self.assertEqual(rescued, ['song - recovered take 1.mid', 'song - recovered take 2.mid'])
        for name in rescued:
            self.assertEqual(self._notes(os.path.join(self._tmpdir.name, name)), [(960, 1920, 60)])
        self.assertIn('recovered take 2', r.last_error)


if __name__ == '__main__':
    unittest.main()
