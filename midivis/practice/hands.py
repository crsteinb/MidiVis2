'''Which hand plays a note, and leaving chosen notes out of the audio.'''
from __future__ import annotations

import io
import re
from collections.abc import Callable

import mido

from midivis.midi.channel_remap import DRUM_CHANNEL
from midivis.notation.engraver import default_staff_of

RIGHT, LEFT = 'right', 'left'

# "RightHand", "Piano (Left)", "RH", "Piano L.H." -- but not "Bright" or "Cleft".
_NAMES = {
    RIGHT: re.compile(r'(?<![A-Za-z])(right|r\.?h\b)', re.IGNORECASE),
    LEFT: re.compile(r'(?<![A-Za-z])(left|l\.?h\b)', re.IGNORECASE),
}


def hand_of_track(name: str) -> str | None:
    '''The hand a track is named after, or None if its name doesn't say.'''
    found = [hand for hand, pattern in _NAMES.items() if pattern.search(name)]
    return found[0] if len(found) == 1 else None


def assign_hands(tracks: dict[int, str]) -> Callable[[int, int], str]:
    '''(track_id, note) -> hand. By track name where that says, otherwise by the
    staff the note is written on (the traditional view's split at middle C).
    '''
    named = {tid: hand for tid, name in tracks.items() if (hand := hand_of_track(name))}

    def hand_of(track_id: int, note: int) -> str:
        return named.get(track_id) or (
            RIGHT if default_staff_of(note) == 'treble' else LEFT)
    return hand_of


def filter_notes(midi_bytes: bytes, keep: Callable[[int, int, bool], bool]) -> bytes:
    '''Drop the notes for which keep(track_id, note, is_drum) is false, changing
    nothing else. track_id follows midi.load's convention.

    Both hands are often on one channel, or even in one track, so channel muting
    can't tell them apart; and this works the same on every audio backend.
    '''
    mid = mido.MidiFile(file=io.BytesIO(midi_bytes), clip=True)
    for i, track in enumerate(mid.tracks):
        kept, pending = [], 0   # delta time carried over from dropped events
        for msg in track:
            if msg.type in ('note_on', 'note_off') and not keep(
                    i if mid.type == 1 else msg.channel, msg.note,
                    msg.channel == DRUM_CHANNEL):
                pending += msg.time
                continue
            kept.append(msg.copy(time=msg.time + pending) if pending else msg)
            pending = 0
        track[:] = kept
    out = io.BytesIO()
    mid.save(file=out)
    return out.getvalue()
