'''Track -> MIDI channel assignment (Plan Part 3.2).

Ported from the old repo's midi_processing.remap_channels. Assigns every
note-bearing track a unique channel so channel-based mute filtering is
track-accurate regardless of the file's original channel layout: drum tracks
(any note on channel 9) are pinned to channel 9, melodic tracks draw from the
remaining 15-channel pool.

Milestone 5 edge-case fix: real MIDI only has 16 channels, so a file with
more than 15 melodic tracks or more than one drum track cannot be given
every track its own channel -- some tracks are structurally forced to share
one. `remap_channels` already degrades gracefully in that case (falls back
to the track's own original channel rather than crashing or silently
colliding two tracks writes-over-each-other), but per-track mute is only
*accurate* when every track has a channel nobody else uses -- once two
tracks share a channel, muting one also mutes the other (the mute mechanism
is channel-based -- see FluidPlayerBackend.set_channel_muted -- and cannot
distinguish two tracks that arrive on the same channel without a much larger
redesign to track-level event filtering). Rather than silently accept that
degraded behavior, `remap_channels` now also returns `warnings`: human-
readable strings naming exactly which tracks will share mute groups, so the
app can surface it (Plan Part 3.2 says "detect and warn (or auto-split)" --
warn is the fix chosen here, not auto-split, since auto-split would require
that track-level filtering redesign rather than being a contained edge-case
fix).
'''
from __future__ import annotations

import copy
import io

import mido

DRUM_CHANNEL = 9
_MELODIC_POOL = [c for c in range(16) if c != DRUM_CHANNEL]


def remap_channels(mid: mido.MidiFile) -> tuple[bytes, dict[int, int], list[str]]:
    '''Return (bytes, {track_id: channel}, warnings) with each note-bearing
    track assigned a unique MIDI channel where possible. track_id matches
    midi.load's convention: track index for SMF type 1, original channel for
    type 0. `warnings` is empty in the common case (every track gets its own
    channel) and otherwise names which tracks were forced to share one --
    see the module docstring.
    '''
    track_orig: dict[int, set[int]] = {}
    for i, track in enumerate(mid.tracks):
        chs = {m.channel for m in track if m.type == 'note_on' and m.velocity > 0}
        if chs:
            track_orig[i] = chs

    drum_tracks = sorted(tid for tid, chs in track_orig.items() if DRUM_CHANNEL in chs)
    melodic_tracks = sorted(tid for tid in track_orig if tid not in drum_tracks)

    used: set[int] = set()
    ch_assign: dict[int, int] = {}
    overflow_melodic: list[int] = []
    melodic_idx = 0
    for tid in melodic_tracks:
        while melodic_idx < len(_MELODIC_POOL) and _MELODIC_POOL[melodic_idx] in used:
            melodic_idx += 1
        if melodic_idx >= len(_MELODIC_POOL):
            ch_assign[tid] = min(track_orig[tid])
            overflow_melodic.append(tid)
        else:
            ch_assign[tid] = _MELODIC_POOL[melodic_idx]
            used.add(_MELODIC_POOL[melodic_idx])
            melodic_idx += 1
    for tid in drum_tracks:
        ch_assign[tid] = DRUM_CHANNEL
        used.add(DRUM_CHANNEL)

    warnings: list[str] = []
    if len(drum_tracks) > 1:
        warnings.append(
            f'{len(drum_tracks)} drum tracks all share channel {DRUM_CHANNEL} '
            '(only one percussion channel exists) -- muting one will mute all of them.')
    if overflow_melodic:
        warnings.append(
            f'{len(overflow_melodic)} melodic track(s) exceed the 15 available melodic '
            'channels and share a channel with another track -- muting one may mute both.')
    for msg in warnings:
        print(f'[channel_remap] {msg}')

    if all(track_orig.get(tid) == {ch} for tid, ch in ch_assign.items()):
        buf = io.BytesIO()
        mid.save(file=buf)
        return buf.getvalue(), ch_assign, warnings

    mid2 = copy.deepcopy(mid)
    for tid, new_ch in ch_assign.items():
        for j, msg in enumerate(mid2.tracks[tid]):
            if hasattr(msg, 'channel') and msg.channel != new_ch:
                mid2.tracks[tid][j] = msg.copy(channel=new_ch)

    buf = io.BytesIO()
    mid2.save(file=buf)
    return buf.getvalue(), ch_assign, warnings
