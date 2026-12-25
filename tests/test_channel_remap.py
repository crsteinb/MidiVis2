import io
import unittest

import mido

from midivis.midi.channel_remap import DRUM_CHANNEL, remap, remap_channels


def _track(channel, notes=(60,)):
    t = mido.MidiTrack()
    for n in notes:
        t.append(mido.Message('note_on', channel=channel, note=n, velocity=80, time=0))
        t.append(mido.Message('note_off', channel=channel, note=n, velocity=0, time=10))
    return t


def _type1_midi(tracks):
    mid = mido.MidiFile(type=1, ticks_per_beat=480)
    for t in tracks:
        mid.tracks.append(t)
    return mid


class RemapChannelsTest(unittest.TestCase):
    def test_already_unique_channels_unchanged_and_bytes_reload(self):
        mid = _type1_midi([_track(0), _track(1)])
        data, assign, warnings = remap_channels(mid)
        self.assertEqual(assign, {0: {0}, 1: {1}})
        self.assertEqual(warnings, [])
        reloaded = mido.MidiFile(file=io.BytesIO(data))
        self.assertEqual(reloaded.type, 1)

    def test_colliding_melodic_channels_get_unique_assignments(self):
        # Both tracks originally on channel 0 -- must be split apart.
        mid = _type1_midi([_track(0), _track(0)])
        data, assign, warnings = remap_channels(mid)
        self.assertEqual(len(set().union(*assign.values())), 2)
        self.assertNotIn(DRUM_CHANNEL, set().union(*assign.values()))
        self.assertEqual(warnings, [])

        reloaded = mido.MidiFile(file=io.BytesIO(data))
        seen_channels = set()
        for i, track in enumerate(reloaded.tracks):
            chs = {m.channel for m in track if m.type == 'note_on'}
            self.assertEqual(chs, assign[i])
            seen_channels |= chs
        self.assertEqual(seen_channels, set().union(*assign.values()))

    def test_drum_track_pinned_to_channel_9(self):
        mid = _type1_midi([_track(9, notes=(38,)), _track(0)])
        _data, assign, warnings = remap_channels(mid)
        self.assertEqual(assign[0], {DRUM_CHANNEL})
        self.assertNotEqual(assign[1], {DRUM_CHANNEL})
        self.assertEqual(warnings, [])

    def test_melodic_tracks_never_assigned_the_drum_channel(self):
        # Several melodic tracks all colliding on channel 5, plus a drum
        # track on channel 9: the melodic tracks must be split across the
        # pool without ever landing on channel 9.
        tracks = [_track(5), _track(5), _track(5), _track(9, notes=(38,))]
        mid = _type1_midi(tracks)
        _data, assign, warnings = remap_channels(mid)
        drum_tid = 3
        self.assertEqual(assign[drum_tid], {DRUM_CHANNEL})
        melodic_assigned = [min(assign[i]) for i in range(3)]
        self.assertEqual(len(set(melodic_assigned)), 3)
        self.assertNotIn(DRUM_CHANNEL, melodic_assigned)
        self.assertEqual(warnings, [])

    def test_tracks_without_notes_are_ignored(self):
        empty = mido.MidiTrack()
        empty.append(mido.MetaMessage('track_name', name='empty', time=0))
        mid = _type1_midi([_track(0), empty])
        _data, assign, warnings = remap_channels(mid)
        self.assertEqual(set(assign.keys()), {0})
        self.assertEqual(warnings, [])

    def test_multiple_drum_tracks_share_channel_9_and_warn(self):
        tracks = [_track(9, notes=(38,)), _track(9, notes=(42,))]
        mid = _type1_midi(tracks)
        _data, assign, warnings = remap_channels(mid)
        self.assertEqual(assign[0], {DRUM_CHANNEL})
        self.assertEqual(assign[1], {DRUM_CHANNEL})
        self.assertEqual(len(warnings), 1)
        self.assertIn('drum', warnings[0].lower())

    def test_more_than_15_melodic_tracks_overflow_and_warn(self):
        # 16 melodic tracks, each on a distinct original channel so none
        # collide with each other before the remap -- still only 15 melodic
        # channels exist, so one must be forced to share.
        tracks = [_track(ch) for ch in range(8)] + [_track(ch) for ch in range(8)]
        mid = _type1_midi(tracks)
        _data, assign, warnings = remap_channels(mid)
        self.assertEqual(len(assign), 16)
        self.assertNotIn(DRUM_CHANNEL, set().union(*assign.values()))
        self.assertEqual(len(warnings), 1)
        self.assertIn('melodic', warnings[0].lower())

    def test_exactly_15_melodic_tracks_fit_with_no_warning(self):
        tracks = [_track(ch) for ch in range(15)]
        mid = _type1_midi(tracks)
        _data, assign, warnings = remap_channels(mid)
        self.assertEqual(len(set().union(*assign.values())), 15)
        self.assertEqual(warnings, [])


def _msg(kind, channel, **kw):
    return mido.Message(kind, channel=channel, **kw)


class SharedChannelEventsTest(unittest.TestCase):
    '''Splitting a shared channel must not change how the file sounds.'''

    def _state(self, tracks):
        '''Remap, play through, and return {(track, note): (program, cc7)} as of
        each note-on.'''
        result = remap(_type1_midi(tracks))
        timed = []
        for tid, track in enumerate(result.mid.tracks):
            tick = 0
            for msg in track:
                tick += msg.time
                timed.append((tick, tid, msg))
        program, volume, heard = {}, {}, {}
        for _tick, tid, msg in sorted(timed, key=lambda e: e[0]):
            if msg.type == 'program_change':
                program[msg.channel] = msg.program
            elif msg.type == 'control_change' and msg.control == 7:
                volume[msg.channel] = msg.value
            elif msg.type == 'note_on' and msg.velocity > 0:
                heard[tid, msg.note] = (program.get(msg.channel), volume.get(msg.channel))
        return result, heard

    def test_track_without_its_own_program_and_volume_follows_the_channels(self):
        right = mido.MidiTrack([_msg('program_change', 0, program=40),
                                _msg('control_change', 0, control=7, value=90), *_track(0)])
        result, heard = self._state([right, _track(0, notes=(48,))])
        self.assertNotEqual(result.channels[0], result.channels[1])
        self.assertEqual(heard, {(0, 60): (40, 90), (1, 48): (40, 90)})

    def test_programs_in_a_track_without_notes_reach_every_split_channel(self):
        setup = mido.MidiTrack([_msg('program_change', 0, program=40),
                                _msg('control_change', 0, control=7, value=90)])
        _result, heard = self._state([setup, _track(0), _track(0, notes=(48,))])
        self.assertEqual(set(heard.values()), {(40, 90)})

    def test_tracks_with_their_own_programs_keep_them(self):
        a = mido.MidiTrack([_msg('program_change', 0, program=1), *_track(0)])
        b = mido.MidiTrack([_msg('program_change', 0, program=2), *_track(0, notes=(48,))])
        _result, heard = self._state([a, b])
        self.assertEqual({k: v[0] for k, v in heard.items()}, {(0, 60): 1, (1, 48): 2})

    def test_track_on_several_channels_keeps_them_apart(self):
        multi = mido.MidiTrack([_msg('program_change', 0, program=1),
                                _msg('program_change', 1, program=2),
                                *_track(0), *_track(1, notes=(48,)), *_track(9, notes=(38,))])
        result, heard = self._state([multi])
        self.assertEqual(result.channels, {0: {0, 1, 9}})
        self.assertEqual({k[1]: v[0] for k, v in heard.items()}, {60: 1, 48: 2, 38: None})

    def test_dropped_events_do_not_shift_later_ones(self):
        # Every melodic channel is mentioned, so the split-off voice has to take one
        # that only carries setup events, which are dropped along with their time.
        setup = mido.MidiTrack([_msg('program_change', ch, program=5, time=10)
                                for ch in range(16) if ch != 9])
        setup.append(mido.MetaMessage('text', text='end', time=10))
        result = remap(_type1_midi([_track(0), _track(0), setup]))
        self.assertEqual(sum(m.time for m in result.mid.tracks[2]), 160)

    def test_type_0_is_left_alone(self):
        mid = mido.MidiFile(type=0)
        mid.tracks.append(mido.MidiTrack([*_track(0), *_track(1), *_track(9)]))
        result = remap(mid)
        self.assertIs(result.mid, mid)
        self.assertEqual(result.channels, {0: {0}, 1: {1}, 9: {9}})


if __name__ == '__main__':
    unittest.main()
