import ctypes
import io
import unittest
import unittest.mock

import mido

from midivis.audio import sequencer as seq_mod
from midivis.audio.engine import AudioEngine, PlayerStatus
from midivis.audio.fluidsynth_ffi import FluidSynthFFI
from midivis.audio.sequencer import SequencerBackend, build_events, chase_events
from midivis.midi.model import TempoMap

RATE = 1000   # 480 ticks/beat at 120 BPM -> one beat is 500 frames
M = mido.Message


class _FakeFFI(FluidSynthFFI):
    '''Records synth calls, and the song frame each happened at relative to the
    frames written so far. No FluidSynth install or audio device needed.
    '''

    def __init__(self):
        self.calls = []   # (table, name, args without the synth)
        self.written = 0
        self.ccs = {}
        super().__init__(fn=_Table(self, 'fn'), rt=_Table(self, 'rt'))

    def named(self, *names):
        return [(n, *a) for _, n, a in self.calls if n in names]

    def clear(self):
        self.calls.clear()
        self.written = 0


class _Table(dict):
    def __init__(self, ffi, label):
        self.ffi, self.label = ffi, label

    def __missing__(self, name):
        def call(synth, *args):
            if name == 'get_cc':
                args[2]._obj.value = self.ffi.ccs.get(args[:2], 0)
                return 0
            if name == 'cc':
                self.ffi.ccs[args[:2]] = args[2]
            if name == 'write_float':
                self.ffi.written += args[0]
                return 0
            if name in ('noteon', 'noteoff') and self.label == 'rt':
                args = (*args, self.ffi.written)
            self.ffi.calls.append((self.label, name, args))
            return 0
        return call


def _midi(*tracks) -> tuple[bytes, TempoMap]:
    mid = mido.MidiFile(type=1, ticks_per_beat=480)
    for msgs in tracks:
        mid.tracks.append(mido.MidiTrack(msgs))
    buf = io.BytesIO()
    mid.save(file=buf)
    return buf.getvalue(), TempoMap.from_midi(mid)


def _song():
    '''Program/volume, then notes on beats 0, 1, 2; ends on beat 3.'''
    msgs = [M('program_change', program=5), M('control_change', control=7, value=90)]
    for n in (60, 62, 64):
        msgs += [M('note_on', note=n, velocity=100), M('note_off', note=n, time=480)]
    return _midi(msgs)


class SequencerTestCase(unittest.TestCase):
    def setUp(self):
        self.ffi = _FakeFFI()
        self.engine = SequencerBackend(self.ffi, object(), RATE)
        self.engine._ensure_stream = lambda: True
        self.engine.load(*_song())
        self.ffi.clear()

    def render(self, frames, block=64):
        while frames > 0:
            n = min(block, frames)
            self.engine.render((ctypes.c_float * (n * 2))(), n)
            frames -= n


class BuildEventsTest(unittest.TestCase):
    def test_frames_follow_tempo_changes(self):
        data, tm = _midi(
            [mido.MetaMessage('set_tempo', tempo=500_000),
             mido.MetaMessage('set_tempo', tempo=1_000_000, time=480)],
            [M('note_on', note=60, time=480), M('note_off', note=60, time=480)])
        frames, messages, end = build_events(data, tm, RATE)
        self.assertEqual(frames, [500, 1500])
        self.assertEqual([m.type for m in messages], ['note_on', 'note_off'])
        self.assertEqual(end, 1500)

    def test_end_includes_trailing_silence_and_ties_keep_track_order(self):
        data, tm = _midi(
            [M('program_change', program=1), mido.MetaMessage('end_of_track', time=960)],
            [M('note_on', note=60)])
        frames, messages, end = build_events(data, tm, RATE)
        self.assertEqual([m.type for m in messages], ['program_change', 'note_on'])
        self.assertEqual(end, 1000)


class ChaseEventsTest(unittest.TestCase):
    def test_keeps_latest_value_per_channel_and_drops_notes(self):
        cc = lambda v, ch=0: M('control_change', control=7, value=v, channel=ch)
        self.assertEqual(
            chase_events([cc(1), M('note_on', note=60), cc(2), cc(3, ch=1),
                          M('pitchwheel', pitch=5), M('pitchwheel', pitch=9)]),
            [cc(2), cc(3, ch=1), M('pitchwheel', pitch=9)])

    def test_order_dependent_events_all_survive_in_order(self):
        seq = [M('control_change', control=0, value=8), M('program_change', program=1),
               M('control_change', control=101, value=0), M('control_change', control=100, value=0),
               M('control_change', control=6, value=12),
               M('control_change', control=101, value=0), M('control_change', control=100, value=1),
               M('control_change', control=6, value=64)]
        self.assertEqual(chase_events(seq), seq)


class PlaybackTest(SequencerTestCase):
    def test_satisfies_engine_protocol(self):
        self.assertIsInstance(self.engine, AudioEngine)

    def test_notes_land_on_exact_frames_regardless_of_block_size(self):
        for block in (7, 64, 480, 2000):
            with self.subTest(block=block):
                self.engine.stop()
                self.engine.play()
                self.ffi.clear()
                self.render(1500, block)
                self.assertEqual([(c[2], c[4]) for c in self.ffi.named('noteon')],
                                 [(60, 0), (62, 500), (64, 1000)])

    def test_audio_thread_only_uses_gil_holding_table(self):
        self.engine.play()
        self.ffi.clear()
        self.render(1500)
        self.assertEqual({table for table, _, _ in self.ffi.calls}, {'rt'})

    def test_clock_follows_rendered_audio_and_stalls_with_it(self):
        with unittest.mock.patch.object(seq_mod.time, 'perf_counter') as now:
            now.return_value = 100.0
            self.engine.play()
            now.return_value = 101.0   # no block rendered yet: hold
            self.assertEqual(self.engine.get_clock_seconds(), 0.0)
            self.render(100, block=100)
            now.return_value = 101.05
            self.assertAlmostEqual(self.engine.get_clock_seconds(), 0.05)
            now.return_value = 200.0   # stream stalled
            stalled = self.engine.get_clock_seconds()
            self.assertAlmostEqual(stalled, 0.1 + seq_mod._CLOCK_SLACK_S)
            self.render(100, block=100)   # resumes behind what was shown
            self.assertEqual(self.engine.get_clock_seconds(), stalled)
            now.return_value = 200.09
            self.assertAlmostEqual(self.engine.get_clock_seconds(), 0.19)

    def test_nothing_is_sent_while_paused_and_resume_continues(self):
        self.engine.play()
        self.render(300)
        self.engine.pause()
        self.assertEqual(self.engine.get_status(), PlayerStatus.READY)
        self.assertEqual(self.engine.get_clock_seconds(), 0.3)
        self.ffi.clear()
        self.render(5000)
        self.assertEqual(self.ffi.calls, [])
        self.engine.play()
        self.ffi.clear()
        self.render(300)
        self.assertEqual([(c[2], c[4]) for c in self.ffi.named('noteon')], [(62, 200)])

    def test_pause_releases_notes_and_pedal(self):
        self.engine.play()
        self.render(100)
        self.ffi.ccs.update({(0, 64): 127, (0, 66): 100})
        self.ffi.clear()
        self.engine.pause()
        self.assertEqual(self.ffi.named('cc', 'notes_off'),
                         [('cc', 0, 64, 0), ('cc', 0, 66, 0), ('notes_off', 0)])
        self.engine.cc(0, 66, 0)   # the player lets go of the pedal while paused
        self.ffi.clear()
        self.engine.play()
        self.assertEqual(self.ffi.named('cc'), [('cc', 0, 64, 127)])

    def test_resume_does_not_replay_song_state(self):
        # A GM reset sysex replayed here would cut held live notes.
        self.engine.play()
        self.render(100)
        self.engine.pause()
        self.ffi.clear()
        self.engine.play()
        self.assertEqual(self.ffi.calls, [])

    def test_live_program_survives_reset_sysex(self):
        gm_reset = M('sysex', data=(0x7E, 0x7F, 0x09, 0x01))
        self.engine.load(*_midi([gm_reset, M('note_on', note=60),
                                 M('note_off', note=60, time=960)]))
        self.engine.program_change(3, 40)
        for action in (lambda: self.engine.seek(0.5),
                       lambda: (self.engine.seek(0), self.engine.play(), self.render(64))):
            self.ffi.clear()
            action()
            names = [c[0] for c in self.ffi.named('sysex', 'prog')]
            self.assertEqual(names[-2:], ['sysex', 'prog'])
            self.assertEqual(self.ffi.named('prog')[-1], ('prog', 3, 40))

    def test_seek_while_paused_then_play_starts_there(self):
        self.engine.seek(1.0)
        self.assertEqual(self.engine.get_clock_seconds(), 1.0)
        self.assertEqual(self.ffi.named('system_reset', 'prog', 'cc'),
                         [('system_reset',), ('prog', 0, 5), ('cc', 0, 7, 90)])
        self.engine.play()
        self.ffi.clear()
        self.render(100)
        self.assertEqual([(c[2], c[4]) for c in self.ffi.named('noteon')], [(64, 0)])

    def test_seek_while_playing_keeps_playing(self):
        self.engine.play()
        self.render(1200)
        self.engine.seek(0.25)
        self.assertEqual(self.engine.get_status(), PlayerStatus.PLAYING)
        self.ffi.clear()
        self.render(300)
        self.assertEqual([(c[2], c[4]) for c in self.ffi.named('noteon')], [(62, 250)])

    def test_done_at_end_keeps_advancing_until_stopped(self):
        self.engine.play()
        self.render(1499)
        self.assertEqual(self.engine.get_status(), PlayerStatus.PLAYING)
        self.render(501)
        self.assertEqual(self.engine.get_status(), PlayerStatus.DONE)
        self.assertEqual(self.engine._pos, 2000)
        self.engine.stop()
        self.assertEqual(self.engine.get_status(), PlayerStatus.READY)
        self.assertEqual(self.engine.get_clock_seconds(), 0.0)

    def test_mute_drops_song_notes_but_not_note_offs_or_live_notes(self):
        self.engine.set_channel_muted(0, True)
        self.engine.play()
        self.render(1500)
        self.assertEqual(self.ffi.named('noteon'), [])
        self.assertEqual(len(self.ffi.named('noteoff')), 2)
        self.engine.note_on(0, 60, 100)
        self.assertEqual(self.ffi.named('noteon'), [('noteon', 0, 60, 100)])

    def test_live_program_survives_seek_on_unused_channel(self):
        self.engine.program_change(3, 40)
        self.engine.seek(0.5)
        self.assertIn(('prog', 3, 40), self.ffi.named('prog')[1:])

    def test_live_calls_after_shutdown_are_ignored(self):
        self.engine.shutdown()
        self.ffi.clear()
        self.engine.note_on(0, 60, 100)
        self.engine.cc(0, 64, 127)
        self.assertEqual(self.ffi.calls, [])

    def test_play_refused_when_no_device_is_available(self):
        self.engine._ensure_stream = lambda: False
        self.engine.play()
        self.assertEqual(self.engine.get_status(), PlayerStatus.READY)


class PracticeTimingTest(SequencerTestCase):
    '''Tempo scaling, looping and count-in.'''

    def onsets(self):
        return [(c[2], c[4]) for c in self.ffi.named('noteon')]

    def test_half_tempo_doubles_every_distance(self):
        self.engine.set_tempo_scale(0.5)
        self.engine.play()
        self.render(2999)
        self.assertEqual(self.onsets(), [(60, 0), (62, 1000), (64, 2000)])
        self.assertEqual(self.engine.get_status(), PlayerStatus.PLAYING)
        self.render(1)
        self.assertEqual(self.engine.get_status(), PlayerStatus.DONE)
        self.engine.pause()
        self.assertAlmostEqual(self.engine.get_clock_seconds(), 1.5)

    def test_tempo_change_mid_song_keeps_the_place(self):
        self.engine.play()
        self.render(500)   # the note at 500 hasn't been sent yet
        self.engine.set_tempo_scale(0.5)
        self.assertAlmostEqual(self.engine.get_clock_seconds(), 0.5)
        self.render(300)
        self.engine.set_tempo_scale(1.25)
        self.assertAlmostEqual(self.engine._pos / RATE * 1.25, 0.65)
        self.render(281)
        self.assertEqual(self.onsets(), [(60, 0), (62, 500), (64, 1080)])

    def test_seek_lands_on_the_note_at_any_tempo(self):
        for percent in range(25, 155, 5):
            with self.subTest(percent=percent):
                self.engine.set_tempo_scale(percent / 100)
                self.engine.seek(0.5)
                self.engine.play()
                self.ffi.clear()
                self.render(1)
                self.assertEqual(self.onsets(), [(62, 0)])
                self.engine.stop()

    def test_loop_repeats_exactly(self):
        for block in (7, 64, 700, 3000):   # up to several repeats in one block
            with self.subTest(block=block):
                self.engine.stop()
                self.engine.set_loop((0.5, 1.0))
                self.engine.play()
                self.ffi.clear()
                self.render(2400, block)
                self.assertEqual(self.onsets(),
                                 [(60, 0), (62, 500), (62, 1000), (62, 1500), (62, 2000)])

    def test_loop_up_to_the_end_never_finishes(self):
        self.engine.set_loop((1.0, 1.5))
        self.engine.play()
        self.render(1500)
        self.assertEqual(self.engine.get_status(), PlayerStatus.DONE)   # for no time at all
        self.render(1)
        self.assertEqual(self.engine.get_status(), PlayerStatus.PLAYING)
        self.engine.set_loop(None)
        self.render(1000)
        self.assertEqual(self.engine.get_status(), PlayerStatus.DONE)

    def test_a_loop_already_passed_is_ignored(self):
        self.engine.seek(1.0)
        self.engine.set_loop((0.0, 0.5))
        self.engine.play()
        self.render(600)
        self.assertEqual(self.engine.get_status(), PlayerStatus.DONE)

    def test_jump_back_releases_notes_and_uses_the_audio_thread_table(self):
        self.engine.set_loop((0.5, 1.0))
        self.engine.play()
        self.render(1000)
        self.ffi.clear()
        self.render(1)
        self.assertEqual({table for table, _, _ in self.ffi.calls}, {'rt'})
        names = [c[0] for c in self.ffi.named('cc', 'notes_off', 'noteon')]
        self.assertLess(names.index('notes_off'), names.index('noteon'))
        self.assertIn(('cc', 0, 64, 0), self.ffi.named('cc'))
        self.assertIn(('cc', 0, 7, 90), self.ffi.named('cc'))

    def test_clock_is_continuous_apart_from_the_jump(self):
        with unittest.mock.patch.object(seq_mod.time, 'perf_counter') as now:
            now.return_value = 0.0
            self.engine._stream = unittest.mock.Mock(latency=0.05)
            self.engine.set_loop((0.5, 1.0))
            self.engine.seek(0.9)
            self.engine.play()
            clock, heard = [], []
            for i in range(12):
                now.return_value = i * 0.02
                self.render(20, block=20)
                clock.append(round(self.engine.get_clock_seconds(), 3))
                heard.append(round(self.engine.get_heard_seconds(), 3))
        self.assertEqual(clock, [0.9, 0.92, 0.94, 0.96, 0.98] + [
            round(0.5 + 0.02 * i, 3) for i in range(7)])
        # Still in the previous pass while the new one isn't audible yet.
        self.assertEqual(heard, [0.9, 0.9, 0.9, 0.91, 0.93, 0.95, 0.97, 0.99,
                                 0.51, 0.53, 0.55, 0.57])

    def test_heard_position_scales_the_latency(self):
        with unittest.mock.patch.object(seq_mod.time, 'perf_counter') as now:
            now.return_value = 0.0
            self.engine._stream = unittest.mock.Mock(latency=0.1)
            self.engine.set_tempo_scale(0.5)
            self.engine.play()
            for i in range(41):
                now.return_value = i * 0.01
                self.render(10, block=10)
            self.assertAlmostEqual(self.engine.get_clock_seconds(), 0.2)
            self.assertAlmostEqual(self.engine.get_heard_seconds(), 0.15)

    def test_a_reader_holding_the_old_clock_cannot_disturb_a_seek(self):
        self.engine.play()
        self.render(1000)
        old = self.engine._clock
        self.engine.seek(0.0)
        old.now()
        self.assertEqual(self.engine.get_clock_seconds(), 0.0)

    def test_count_in_clicks_then_starts_on_time(self):
        self.engine.seek(0.5)
        self.engine.play([(0.4, True), (0.2, False)])
        self.assertAlmostEqual(self.engine.get_clock_seconds(), 0.1)
        self.ffi.clear()
        self.render(500, block=64)
        notes = [(c[1], c[2], c[4]) for c in self.ffi.named('noteon')]
        self.assertEqual(notes, [(9, 76, 0), (9, 77, 200), (0, 62, 400)])

    def test_count_in_from_the_start_runs_below_zero(self):
        self.engine.play([(0.4, True)])
        self.render(100)
        self.assertLess(self.engine.get_clock_seconds(), 0)

    def test_pause_or_seek_cancels_a_count_in(self):
        self.engine.seek(0.5)
        self.engine.play([(0.4, True), (0.2, False)])
        self.render(100)
        self.engine.pause()
        self.assertEqual(self.engine.get_clock_seconds(), 0.5)
        self.engine.play()
        self.ffi.clear()
        self.render(300)
        self.assertEqual(self.onsets(), [(62, 0)])

    def test_tempo_change_during_count_in(self):
        self.engine.seek(0.5)
        self.engine.play([(0.4, True), (0.2, False)])
        self.render(100)
        self.engine.set_tempo_scale(0.5)
        self.ffi.clear()
        self.render(700)
        self.assertEqual(self.onsets(), [(77, 200), (62, 600)])


class LoopEventsTest(unittest.TestCase):
    def test_restores_what_the_loop_changes(self):
        cc = lambda c, v: M('control_change', control=c, value=v)
        before = [M('sysex', data=(0x7E, 0x7F, 9, 1)), M('program_change', program=5), cc(11, 80)]
        inside = [M('program_change', program=9), cc(7, 20), cc(7, 10), cc(11, 1), cc(1, 50),
                  M('note_on', note=60), M('sysex', data=(1,))]
        # Volume goes back to its default; modulation is covered by the reset.
        self.assertEqual(seq_mod.loop_events(before, inside),
                         [cc(7, 100), M('program_change', program=5), cc(11, 80)])


class DeviceRecoveryTest(SequencerTestCase):
    '''play() after the stream died: reopen, or fail softly and recover later.'''

    def setUp(self):
        super().setUp()
        del self.engine._ensure_stream
        self.engine._stream = unittest.mock.Mock(active=False)
        dev = seq_mod.devices.OutputDevice(0, 'dev', 'A', 48000)
        patcher = unittest.mock.patch.multiple(
            seq_mod.devices, refresh=unittest.mock.DEFAULT,
            default_output_devices=lambda: [dev],
            open_output_stream=unittest.mock.DEFAULT)
        self.mocks = patcher.start()
        self.addCleanup(patcher.stop)

    def test_reopens_at_the_synths_rate(self):
        self.engine.play()
        self.assertEqual(self.engine.get_status(), PlayerStatus.PLAYING)
        device = self.mocks['open_output_stream'].call_args[0][0]
        self.assertEqual((device.sample_rate, device.needs_convert), (RATE, True))

    def test_failed_refresh_does_not_raise_and_can_be_retried(self):
        self.mocks['refresh'].side_effect = RuntimeError('audio service down')
        self.engine.play()
        self.assertEqual(self.engine.get_status(), PlayerStatus.READY)
        self.mocks['refresh'].side_effect = None
        self.engine.play()
        self.assertEqual(self.engine.get_status(), PlayerStatus.PLAYING)

    def test_stream_that_will_not_start_is_closed(self):
        stream = self.mocks['open_output_stream'].return_value
        stream.start.side_effect = RuntimeError('in use')
        self.engine.play()
        stream.close.assert_called_once()
        self.assertEqual(self.engine.get_status(), PlayerStatus.READY)


class DropoutDetectionTest(SequencerTestCase):
    def test_counts_gaps_longer_than_the_buffer(self):
        self.engine._stream = unittest.mock.Mock(latency=0.05)
        out = bytearray(100 * 8)
        with unittest.mock.patch.object(seq_mod.time, 'perf_counter') as now:
            for t in (1.0, 1.1, 1.24, 1.5):   # 100-frame blocks: 100ms + 50ms allowed
                now.return_value = t
                self.engine._callback(memoryview(out), 100, None, 0)
        self.assertEqual(self.engine.underruns, 1)


class RefreshTest(unittest.TestCase):
    def test_recovers_after_a_failed_initialize(self):
        sd = unittest.mock.Mock(_initialized=1)

        def terminate():
            if not sd._initialized:
                raise RuntimeError('PortAudio not initialized')
            sd._initialized -= 1

        def initialize():
            sd._initialized += 1
        sd._terminate.side_effect = terminate
        sd._initialize.side_effect = RuntimeError('service down')
        with unittest.mock.patch.dict('sys.modules', sounddevice=sd):
            with self.assertRaises(RuntimeError):
                seq_mod.devices.refresh()
            sd._initialize.side_effect = initialize
            seq_mod.devices.refresh()
        self.assertEqual(sd._initialized, 1)


class CreateTest(unittest.TestCase):
    def test_reports_every_device_failure(self):
        devs = [seq_mod.devices.OutputDevice(i, 'dev', api, 48000)
                for i, api in enumerate(('A', 'B'))]
        with unittest.mock.patch.object(seq_mod.devices, 'default_output_devices', lambda: devs), \
                unittest.mock.patch.object(seq_mod.devices, 'refresh') as refresh, \
                unittest.mock.patch.object(seq_mod.ffi_mod, 'load', lambda d: _FakeFFI()), \
                unittest.mock.patch.object(SequencerBackend, '_create_on',
                                           side_effect=RuntimeError('nope')):
            with self.assertRaisesRegex(RuntimeError, 'A: nope; B: nope'):
                SequencerBackend.create('bin', 'sf2')
        refresh.assert_called_once()   # picks up devices changed since last time


if __name__ == '__main__':
    unittest.main()
