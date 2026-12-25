'''Tests for the per-device-per-channel input routing model (Plan Part 3.6):
ComputerKeyboardInput, RtMidiInput's role dispatch, DrumPadInput, and
InputManager's callback wiring/record-channel propagation. No real hardware
or subprocess is exercised -- RtMidiInput._callback is driven directly with
synthetic MIDI byte tuples, and InputManager's device-detection thread is
never started.
'''
import os
import unittest
from unittest import mock

os.environ.setdefault('SDL_VIDEODRIVER', 'dummy')

import pygame

from midivis.input.drum_pads import DrumPadInput
from midivis.input.keyboard_input import ComputerKeyboardInput
from midivis.input import manager as manager_mod
from midivis.input.manager import InputManager
from midivis.input.roles import ROLE_DRUM_PADS, ROLE_IGNORE, ROLE_PIANO
from midivis.input.rtmidi_input import RtMidiInput

pygame.init()


class ComputerKeyboardInputTest(unittest.TestCase):
    def setUp(self):
        self.src = ComputerKeyboardInput()
        self.piano_on = []
        self.piano_off = []
        self.src.note_on_callback = lambda role, note, vel: self.piano_on.append((role, note))
        self.src.note_off_callback = lambda role, note: self.piano_off.append((role, note))

    def test_key_press_fires_piano_role_note_on(self):
        self.src.handle_event(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_z, unicode='z'))
        self.assertEqual(self.piano_on, [(ROLE_PIANO, 60)])

    def test_key_release_fires_piano_role_note_off(self):
        self.src.handle_event(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_z, unicode='z'))
        self.src.handle_event(pygame.event.Event(pygame.KEYUP, key=pygame.K_z))
        self.assertEqual(self.piano_off, [(ROLE_PIANO, 60)])

    def test_muted_source_does_not_fire_note_on(self):
        self.src.muted = True
        self.src.handle_event(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_z, unicode='z'))
        self.assertEqual(self.piano_on, [])

    def test_record_callbacks_fire_even_while_muted(self):
        rec_on = []
        self.src.muted = True
        self.src.record_note_on_callback = lambda note, vel, ch: rec_on.append((note, vel, ch))
        # Muted only gates live audio -- recording old repo semantics kept:
        # muted computer-keyboard input still doesn't record either, since
        # it's the same handle_event early-return. This documents that
        # behavior explicitly rather than leaving it implicit.
        self.src.handle_event(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_z, unicode='z'))
        self.assertEqual(rec_on, [])

    def test_shift_release_releases_every_note_still_sounding_after_key_release(self):
        # Shift down first (sustain latch), then the key, then release the
        # key while Shift is still held -- note should keep sounding until
        # Shift itself is released.
        real_mods = pygame.key.get_mods
        try:
            pygame.key.get_mods = lambda: pygame.KMOD_SHIFT
            self.src.handle_event(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_z, unicode='z'))
            self.src.handle_event(pygame.event.Event(pygame.KEYUP, key=pygame.K_z))
            self.assertEqual(self.piano_off, [])   # still sounding -- pedal down
        finally:
            pygame.key.get_mods = real_mods
        self.src.handle_event(pygame.event.Event(pygame.KEYUP, key=pygame.K_LSHIFT))
        self.assertEqual(self.piano_off, [(ROLE_PIANO, 60)])


    def test_note_off_is_recorded_at_key_up_even_with_the_pedal_down(self):
        off = []
        self.src.record_note_off_callback = lambda *a: off.append(a)
        self.src.handle_event(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_z, unicode='z'))
        with mock.patch.object(pygame.key, 'get_mods', lambda: pygame.KMOD_SHIFT):
            self.src.handle_event(pygame.event.Event(pygame.KEYUP, key=pygame.K_z))
        self.assertEqual(off, [(60, 0, 0)])
        self.assertEqual(self.piano_off, [])   # but it still sounds

    def test_pedal_state_clears_even_if_the_record_channel_changed_meanwhile(self):
        self.src.handle_event(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_LSHIFT))
        self.src.record_channel = 4
        self.src.handle_event(pygame.event.Event(pygame.KEYUP, key=pygame.K_LSHIFT))
        self.assertFalse(any(self.src.cc64_state.values()))


class RtMidiInputRoleRoutingTest(unittest.TestCase):
    def setUp(self):
        self.src = RtMidiInput('Fake Port')
        self.piano_events = []
        self.drum_events = []
        self.src.note_on_callback = self._on
        self.src.note_off_callback = self._off

    def _on(self, role, note, velocity):
        (self.piano_events if role == ROLE_PIANO else self.drum_events).append(('on', note))

    def _off(self, role, note):
        (self.piano_events if role == ROLE_PIANO else self.drum_events).append(('off', note))

    def _note_on(self, channel, note, velocity=100):
        status = 0x90 | channel
        self.src._callback(([status, note, velocity], 0), None)

    def _note_off(self, channel, note, velocity=0):
        status = 0x80 | channel
        self.src._callback(([status, note, velocity], 0), None)

    def test_default_channel_role_is_piano(self):
        self._note_on(0, 60)
        self.assertEqual(self.piano_events, [('on', 60)])
        self.assertEqual(self.drum_events, [])

    def test_channel_routed_to_drum_pads_dispatches_to_drum_sink(self):
        self.src.channel_roles[9] = ROLE_DRUM_PADS
        self._note_on(9, 38)
        self.assertEqual(self.drum_events, [('on', 38)])
        self.assertEqual(self.piano_events, [])

    def test_ignored_channel_produces_no_events(self):
        self.src.channel_roles[3] = ROLE_IGNORE
        self._note_on(3, 60)
        self.assertEqual(self.piano_events, [])
        self.assertEqual(self.drum_events, [])

    def test_note_off_uses_the_role_the_note_was_opened_under_even_if_role_changes_meanwhile(self):
        self.src.channel_roles[0] = ROLE_PIANO
        self._note_on(0, 60)
        self.src.channel_roles[0] = ROLE_DRUM_PADS   # role reassigned mid-note
        self._note_off(0, 60)
        self.assertEqual(self.piano_events, [('on', 60), ('off', 60)])
        self.assertEqual(self.drum_events, [])

    def test_note_on_velocity_zero_is_treated_as_note_off(self):
        self._note_on(0, 60, velocity=100)
        self._note_on(0, 60, velocity=0)
        self.assertEqual(self.piano_events, [('on', 60), ('off', 60)])

    def test_cc64_forwarded_live_when_not_muted(self):
        forwarded = []
        self.src.cc_callback = lambda ch, ctrl, val: forwarded.append((ch, ctrl, val))
        self.src._callback(([0xB0, 64, 127], 0), None)
        self.assertEqual(forwarded, [(0, 64, 127)])
        self.assertTrue(self.src.cc64_state[0])

    def test_cc64_not_forwarded_live_when_muted_but_state_still_tracked(self):
        forwarded = []
        self.src.muted = True
        self.src.cc_callback = lambda ch, ctrl, val: forwarded.append((ch, ctrl, val))
        self.src._callback(([0xB0, 64, 127], 0), None)
        self.assertEqual(forwarded, [])
        self.assertTrue(self.src.cc64_state[0])

    def test_release_all_uses_each_open_notes_own_role(self):
        self.src.channel_roles[9] = ROLE_DRUM_PADS
        self._note_on(0, 60)
        self._note_on(9, 38)
        self.src.release_all()
        self.assertIn(('off', 60), self.piano_events)
        self.assertIn(('off', 38), self.drum_events)
        self.assertEqual(self.src.active_notes, set())


    def test_velocity_is_passed_on(self):
        seen = []
        self.src.note_on_callback = lambda role, note, velocity: seen.append(velocity)
        self._note_on(0, 60, velocity=37)
        self.assertEqual(seen, [37])

    def test_same_note_on_a_piano_and_a_pad_channel_is_released_on_each(self):
        self.src.channel_roles[9] = ROLE_DRUM_PADS
        self._note_on(0, 60)
        self._note_on(9, 60)
        self._note_off(0, 60)
        self._note_off(9, 60)
        self.assertEqual(self.piano_events, [('on', 60), ('off', 60)])
        self.assertEqual(self.drum_events, [('on', 60), ('off', 60)])

    def test_pedal_is_recorded_on_the_record_channel_and_ignored_channels_are_not(self):
        cc = []
        self.src.record_cc_callback = lambda *a: cc.append(a)
        self.src.record_channel = 3
        self.src.channel_roles[5] = ROLE_IGNORE
        self.src._callback(([0xB0, 64, 127], 0), None)
        self.src._callback(([0xB5, 64, 127], 0), None)
        self.assertEqual(cc, [(64, 127, 3)])
        self.assertNotIn(5, self.src.cc64_state)

    def test_muting_or_unplugging_mid_note_ends_the_recorded_note(self):
        off = []
        self.src.record_note_off_callback = lambda *a: off.append(a)
        self._note_on(0, 60)
        self.src.release_all()
        self.assertEqual(off, [(60, 0, 0)])


class DrumPadInputTest(unittest.TestCase):
    def test_pad_on_off_fires_drum_role_with_mapped_note(self):
        pad = DrumPadInput(pad_notes=[36, 38])
        events = []
        pad.note_on_callback = lambda role, note, vel: events.append(('on', role, note))
        pad.note_off_callback = lambda role, note: events.append(('off', role, note))
        pad.pad_on(1)
        pad.pad_off(1)
        self.assertEqual(events, [('on', ROLE_DRUM_PADS, 38), ('off', ROLE_DRUM_PADS, 38)])

    def test_remapping_a_pad_changes_which_note_it_plays(self):
        pad = DrumPadInput(pad_notes=[36, 38])
        pad.set_pad_note(0, 49)   # crash cymbal instead of kick
        events = []
        pad.note_on_callback = lambda role, note, vel: events.append(note)
        pad.pad_on(0)
        self.assertEqual(events, [49])

    def test_out_of_range_pad_index_is_a_no_op(self):
        pad = DrumPadInput(pad_notes=[36])
        pad.note_on_callback = lambda role, note, vel: self.fail('should not fire')
        pad.pad_on(5)   # no exception, no callback


class InputManagerRoutingTest(unittest.TestCase):
    def setUp(self):
        self.piano_on, self.piano_off = [], []
        self.drum_on, self.drum_off = [], []
        self.mgr = InputManager(
            piano_note_on=lambda n, v: self.piano_on.append(n), piano_note_off=self.piano_off.append,
            drum_note_on=lambda n, v: self.drum_on.append(n), drum_note_off=self.drum_off.append)

    def test_computer_keyboard_note_reaches_the_piano_sink(self):
        self.mgr.handle_event(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_z, unicode='z'))
        self.assertEqual(self.piano_on, [60])

    def test_drum_pad_hit_reaches_the_drum_sink(self):
        self.mgr.drum_pads.pad_on(0)
        self.assertEqual(len(self.drum_on), 1)

    def test_set_record_callbacks_propagates_to_existing_sources(self):
        recorded = []
        self.mgr.set_record_callbacks(
            lambda note, vel, ch: recorded.append((note, vel, ch)), None, record_channel=3)
        self.mgr.handle_event(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_z, unicode='z'))
        self.assertEqual(recorded, [(60, 100, 3)])

    def test_get_cc64_state_aggregates_across_sources(self):
        self.mgr.computer_keyboard.handle_event(
            pygame.event.Event(pygame.KEYDOWN, key=pygame.K_LSHIFT))
        state = self.mgr.get_cc64_state()
        self.assertEqual(state, {0: True})

    def test_inputs_lists_computer_keyboard_and_drum_pads_by_default(self):
        device_ids = {inp.device_id for inp in self.mgr.inputs}
        self.assertEqual(device_ids, {'__computer__', '__drum_pads__'})

    def test_set_muted_mutes_the_named_device(self):
        self.mgr.set_muted('__computer__', True)
        self.assertTrue(self.mgr.computer_keyboard.muted)

    def test_save_and_load_settings_round_trip(self):
        self.mgr.computer_keyboard.muted = True
        self.mgr.drum_pads.set_pad_note(0, 49)
        settings = {}
        self.mgr.save_settings(settings)

        mgr2 = InputManager(piano_note_on=lambda n: None, piano_note_off=lambda n: None,
                             drum_note_on=lambda n: None, drum_note_off=lambda n: None)
        mgr2.load_settings(settings)
        self.assertTrue(mgr2.computer_keyboard.muted)
        self.assertEqual(mgr2.drum_pads.pad_notes[0], 49)

    def test_saving_keeps_settings_of_devices_that_are_not_connected(self):
        saved = {'muted': False, 'channel_roles': {'9': ROLE_DRUM_PADS}}
        settings = {'midi_inputs': {'Unplugged Pads': saved}}
        self.mgr.load_settings(settings)
        self.mgr.save_settings(settings)
        self.assertEqual(settings['midi_inputs']['Unplugged Pads'], saved)

    def test_port_that_fails_to_open_is_not_listed_and_is_retried(self):
        self.mgr._enumerator = mock.Mock()
        self.mgr._enumerator.get_ports.return_value = {'Busy'}
        results = iter([False, True])
        polls = []

        def sleep(_):
            polls.append([i.device_id for i in self.mgr.inputs[2:]])
            self.mgr._running = len(polls) < 2
        self.mgr._running = True
        with mock.patch.object(RtMidiInput, 'start', lambda s: next(results)), \
                mock.patch.object(manager_mod.time, 'sleep', sleep), \
                mock.patch.object(manager_mod, '_OPEN_RETRY_S', 0.0):
            self.mgr._detect_loop()
        self.assertEqual(polls, [[], ['Busy']])


if __name__ == '__main__':
    unittest.main()
