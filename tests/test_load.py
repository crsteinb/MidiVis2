import unittest

import mido

from midivis.midi.load import (
    build_measure_times, decode_text, encode_text, get_instruments, get_track_channels, get_track_names, load_timeline,
)
from midivis.midi.model import MeterMap, TempoChange, TempoMap


def _type1_midi(tracks, ticks_per_beat=480):
    mid = mido.MidiFile(type=1, ticks_per_beat=ticks_per_beat)
    for t in tracks:
        mid.tracks.append(t)
    return mid


class LoadTimelineTest(unittest.TestCase):
    def test_simple_note_becomes_one_note_event(self):
        t = mido.MidiTrack([
            mido.Message('note_on', channel=0, note=60, velocity=90, time=0),
            mido.Message('note_off', channel=0, note=60, velocity=0, time=480),
        ])
        mid = _type1_midi([t])
        tempo_map = TempoMap.from_midi(mid)
        timeline = load_timeline(mid, tempo_map)

        self.assertEqual(len(timeline.note_events), 1)
        ne = timeline.note_events[0]
        self.assertEqual((ne.start_tick, ne.end_tick, ne.note, ne.velocity, ne.channel, ne.track_id),
                          (0, 480, 60, 90, 0, 0))

    def test_sustain_pedal_extends_note_past_release(self):
        # Note released at tick 100 while the pedal is down should keep
        # sounding until the pedal lifts at tick 300, not end at tick 100.
        t = mido.MidiTrack([
            mido.Message('control_change', channel=0, control=64, value=127, time=0),
            mido.Message('note_on', channel=0, note=60, velocity=90, time=0),
            mido.Message('note_off', channel=0, note=60, velocity=0, time=100),
            mido.Message('control_change', channel=0, control=64, value=0, time=200),
        ])
        mid = _type1_midi([t])
        tempo_map = TempoMap.from_midi(mid)
        timeline = load_timeline(mid, tempo_map)

        self.assertEqual(len(timeline.note_events), 1)
        ne = timeline.note_events[0]
        self.assertEqual(ne.start_tick, 0)
        self.assertEqual(ne.end_tick, 300)

    def test_note_without_note_off_extends_to_last_event(self):
        t = mido.MidiTrack([
            mido.Message('note_on', channel=0, note=60, velocity=90, time=0),
            mido.Message('note_on', channel=0, note=64, velocity=90, time=100),
            mido.Message('note_off', channel=0, note=64, velocity=0, time=100),
        ])
        mid = _type1_midi([t])
        tempo_map = TempoMap.from_midi(mid)
        timeline = load_timeline(mid, tempo_map)

        unterminated = next(ne for ne in timeline.note_events if ne.note == 60)
        self.assertGreaterEqual(unterminated.end_tick, 200)

    def test_overlapping_same_note_pairs_in_order(self):
        # Two overlapping note_on/note_off pairs for the same pitch should
        # pair up FIFO (first on with first off), not collapse into one.
        t = mido.MidiTrack([
            mido.Message('note_on', channel=0, note=60, velocity=90, time=0),
            mido.Message('note_on', channel=0, note=60, velocity=90, time=50),
            mido.Message('note_off', channel=0, note=60, velocity=0, time=50),
            mido.Message('note_off', channel=0, note=60, velocity=0, time=50),
        ])
        mid = _type1_midi([t])
        tempo_map = TempoMap.from_midi(mid)
        timeline = load_timeline(mid, tempo_map)
        self.assertEqual(len(timeline.note_events), 2)
        starts = sorted(ne.start_tick for ne in timeline.note_events)
        self.assertEqual(starts, [0, 50])


class TrackMetadataTest(unittest.TestCase):
    def test_get_track_names_uses_track_name_meta_or_fallback(self):
        named = mido.MidiTrack([
            mido.MetaMessage('track_name', name='Melody', time=0),
            mido.Message('note_on', channel=0, note=60, velocity=90, time=0),
        ])
        unnamed = mido.MidiTrack([
            mido.Message('note_on', channel=1, note=62, velocity=90, time=0),
        ])
        mid = _type1_midi([named, unnamed])
        names = get_track_names(mid)
        self.assertEqual(names, {0: 'Melody', 1: 'Track 1'})

    def test_get_track_names_ignores_note_free_tracks(self):
        meta_only = mido.MidiTrack([mido.MetaMessage('track_name', name='Empty', time=0)])
        mid = _type1_midi([meta_only])
        self.assertEqual(get_track_names(mid), {})

    def test_get_track_channels(self):
        t = mido.MidiTrack([
            mido.Message('note_on', channel=3, note=60, velocity=90, time=0),
            mido.Message('note_on', channel=5, note=61, velocity=90, time=0),
        ])
        mid = _type1_midi([t])
        self.assertEqual(get_track_channels(mid), {0: {3, 5}})

    def test_get_instruments(self):
        t = mido.MidiTrack([
            mido.Message('program_change', channel=0, program=40, time=0),
            mido.Message('note_on', channel=0, note=60, velocity=90, time=0),
        ])
        mid = _type1_midi([t])
        self.assertEqual(get_instruments(mid), {0: [40]})


class BuildMeasureTimesTest(unittest.TestCase):
    def _times(self, meter=(), tempos=(), total=10.0):
        return [t for _, t in build_measure_times(
            TempoMap(480, [TempoChange(*c) for c in tempos]), MeterMap(480, list(meter)), total)]

    def test_covers_total_duration(self):
        times = self._times()
        self.assertEqual(times, [0, 2, 4, 6, 8, 10, 12])

    def test_denominator_counts(self):
        self.assertEqual(self._times([(0, 2, 2)], total=3), [0, 2, 4])
        self.assertEqual(self._times([(0, 6, 8)], total=2), [0, 1.5, 3.0])

    def test_follows_tempo_changes(self):
        self.assertEqual(self._times(tempos=[(1920, 1_000_000)], total=6), [0, 2, 6, 10])

    def test_follows_meter_changes_and_restarts_off_the_barline(self):
        self.assertEqual(self._times([(1920, 3, 4), (1920 + 960, 4, 4)], total=4), [0, 2, 3, 5])


class TextTest(unittest.TestCase):
    def test_round_trip(self):
        for text in ('Piano', 'Fl\xfcgel', 'Klavier \u65e5\u672c'):
            encoded = encode_text(text)
            encoded.encode('latin-1')   # what mido needs
            self.assertEqual(decode_text(encoded), text)

    def test_control_characters_are_removed(self):
        self.assertEqual(decode_text('Piano\0\n'), 'Piano')


if __name__ == '__main__':
    unittest.main()
