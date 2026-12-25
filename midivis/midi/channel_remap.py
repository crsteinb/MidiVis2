'''Track -> MIDI channel assignment (Plan Part 3.2).

Per-track mute works by channel, so every note-bearing track needs a channel of
its own. Files often have several tracks on one channel (left/right hand, say);
this moves the extra ones to unused channels while keeping the file sounding the
same.

The unit is a *voice*: one (track, original channel) pair that has notes. A track
playing on several channels is several voices, so its instruments stay apart.

Moving a voice off a shared channel would also separate it from that channel's
programs, volume, pedal etc., which may live in another track (including one with
no notes at all). So those events are copied to every channel the original was
split into -- except that a track with its own events of some kind (its own
program, its own volume...) only follows those, so that two tracks which each set
an instrument both get the one they asked for.

Type 0 files are left alone: there the track list *is* the channels.

MIDI has 15 melodic channels and one percussion channel. Voices that don't fit
stay on their original channel and share a mute group; `warnings` says so.
'''
from __future__ import annotations

import copy
import io
from dataclasses import dataclass

import mido

DRUM_CHANNEL = 9
_MELODIC_POOL = [c for c in range(16) if c != DRUM_CHANNEL]
_PER_NOTE = ('note_on', 'note_off', 'polytouch')
_BANK_SELECT = (0, 32)
_PARAMETER_CCS = (6, 38, 96, 97, 98, 99, 100, 101)


@dataclass
class Remapped:
    mid: mido.MidiFile
    channels: dict[int, set[int]]   # {track_id: channels its notes are on now}
    warnings: list[str]


def _kind(msg: mido.Message):
    '''Groups events that replace each other or only make sense together.'''
    if msg.type == 'control_change':
        if msg.control in _BANK_SELECT:
            return 'program_change'
        if msg.control in _PARAMETER_CCS:
            return 'parameter'
        return ('cc', msg.control)
    return msg.type


def remap(mid: mido.MidiFile) -> Remapped:
    '''track_id matches midi.load's convention: track index for SMF type 1,
    channel for type 0. `mid` itself is not modified.
    '''
    voices: set[tuple[int, int]] = set()
    own_kinds: set[tuple] = set()       # (track, channel, kind) present in the file
    mentioned: set[int] = set()
    for tid, track in enumerate(mid.tracks):
        for msg in track:
            if not hasattr(msg, 'channel'):
                continue
            mentioned.add(msg.channel)
            if msg.type == 'note_on' and msg.velocity > 0:
                voices.add((tid, msg.channel))
            elif msg.type not in _PER_NOTE:
                own_kinds.add((tid, msg.channel, _kind(msg)))

    if mid.type != 1:
        return Remapped(mid, {ch: {ch} for _, ch in voices}, [])

    sounding = {ch for _, ch in voices}
    free = ([c for c in _MELODIC_POOL if c not in mentioned]
            + [c for c in _MELODIC_POOL if c in mentioned and c not in sounding])
    claimed: set[int] = set()
    new_channel: dict[tuple[int, int], int] = {}
    overflow: set[int] = set()
    for tid, ch in sorted(voices):
        if ch == DRUM_CHANNEL or ch not in claimed:
            claimed.add(ch)
            new_channel[tid, ch] = ch
        elif free:
            new_channel[tid, ch] = free.pop(0)
        else:
            new_channel[tid, ch] = ch
            overflow.add(tid)

    channels: dict[int, set[int]] = {}
    for (tid, _), ch in new_channel.items():
        channels.setdefault(tid, set()).add(ch)

    warnings: list[str] = []
    n_drums = sum(1 for _, ch in voices if ch == DRUM_CHANNEL)
    if n_drums > 1:
        warnings.append(
            f'{n_drums} drum tracks all share channel {DRUM_CHANNEL} '
            '(only one percussion channel exists) -- muting one will mute all of them.')
    if overflow:
        warnings.append(
            f'{len(overflow)} melodic track(s) exceed the 15 available melodic '
            'channels and share a channel with another track -- muting one may mute both.')
    for text in warnings:
        print(f'[channel_remap] {text}')

    if all(old == new for (_, old), new in new_channel.items()):
        return Remapped(mid, channels, warnings)

    reassigned = {new for (_, old), new in new_channel.items() if new != old}

    def targets(tid: int, msg: mido.Message) -> list[int]:
        ch = msg.channel
        if msg.type in _PER_NOTE:
            return [new_channel.get((tid, ch), ch)]
        sharing = [t for t, c in voices if c == ch]
        if not sharing:
            # Nothing plays on this channel; if a voice moved in, stay out of its way.
            return [] if ch in reassigned else [ch]
        kind = _kind(msg)
        return sorted({new_channel[t, ch] for t in sharing
                       if t == tid or (t, ch, kind) not in own_kinds})

    out = copy.copy(mid)
    out.tracks = []
    for tid, track in enumerate(mid.tracks):
        new_track = mido.MidiTrack()
        pending = 0   # delta time carried over from dropped events
        for msg in track:
            if not hasattr(msg, 'channel'):
                copies = [msg]
            else:
                copies = [msg.copy(channel=c) for c in targets(tid, msg)]
            if not copies:
                pending += msg.time
                continue
            for i, m in enumerate(copies):
                new_track.append(m.copy(time=msg.time + pending if i == 0 else 0))
            pending = 0
        out.tracks.append(new_track)
    return Remapped(out, channels, warnings)


def to_bytes(mid: mido.MidiFile) -> bytes:
    buf = io.BytesIO()
    mid.save(file=buf)
    return buf.getvalue()


def remap_channels(mid: mido.MidiFile) -> tuple[bytes, dict[int, set[int]], list[str]]:
    '''remap(), serialized: (bytes, {track_id: channels}, warnings).'''
    result = remap(mid)
    return to_bytes(result.mid), result.channels, result.warnings
