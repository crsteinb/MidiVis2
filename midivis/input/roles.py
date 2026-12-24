'''Per-device, per-channel input roles (Plan Part 3.6).

Replaces the old repo's `ChannelAction`, which declared `volume`/`tempo`/
`pitch_bend`/`cc` action kinds but only ever implemented `piano_notes` --
"half-built dead branches" Plan Part 3.7 calls out for removal. This module
keeps exactly the roles that are actually implemented.
'''
from __future__ import annotations

ROLE_PIANO = 'piano'
ROLE_DRUM_PADS = 'drum_pads'
ROLE_IGNORE = 'ignore'

ALL_ROLES = (ROLE_PIANO, ROLE_DRUM_PADS, ROLE_IGNORE)

ROLE_LABELS = {
    ROLE_PIANO: 'Piano',
    ROLE_DRUM_PADS: 'Drum Pads',
    ROLE_IGNORE: 'Ignore',
}
