'''Practice slot (Plan Part 3.5): a row of practice controls above a "highway" of
notes falling towards the on-screen keyboard. Notes line up with KeyboardSlot's
keys as long as the two are the same width, which stacked slots always are.

Only presentation: state and scoring are App.practice's, and every control goes
through App.change_practice().

The highway shows *heard* time (App.heard_elapsed), the same thing key presses are
judged against, so playing when a note touches the line and playing to the sound
come to the same.
'''
from __future__ import annotations

import bisect

import pygame

from midivis.practice.session import HANDS, PLAYBACK, TEMPO_STEP
from midivis.render.slots.slot_base import HANDLE_W, SlotBase, draw_handle
from midivis.render.widgets.button import Button
from midivis.render.widgets.mini_keyboard import FIRST_NOTE, LAST_NOTE, is_black, key_span

AHEAD_S = 4.0        # song seconds visible above the line
LINE_RATIO = 0.86    # height of the line; what's below has already been played
CONTROL_H = 24
_GAP = 6
_MAX_TRACK_NAME = 18

_HAND_LABELS = {'both': 'Both hands', 'right': 'Right hand', 'left': 'Left hand'}
_PLAYBACK_LABELS = {'all': 'Hear: all', 'others': 'Hear: other parts', 'mine': 'Hear: my part'}


def _cycle(options, current):
    return options[(options.index(current) + 1) % len(options)]


class PracticeSlot(SlotBase):
    fixed_height = None

    def __init__(self) -> None:
        super().__init__('practice')
        self._font = None
        self._notes_id = None   # which list _longest was computed for
        self._starts: list[float] = []
        self._longest = 0.0

    # ── Controls ─────────────────────────────────────────────────────────

    def _controls(self, app) -> list[tuple[str, str, dict]]:
        '''(id, text, {'selected', 'enabled', 'width'}). Widths are fixed where the
        text varies, so that controls don't move under the mouse.
        '''
        p = app.practice
        timing = bool(app.engine) and app.engine.practice_timing
        track = 'All tracks' if p.track is None else p.tracks.get(p.track, '?')
        if len(track) > _MAX_TRACK_NAME:
            track = track[:_MAX_TRACK_NAME - 1] + '…'
        bpm = round(app.bpm * app.tempo_scale)
        return [
            ('hand', _HAND_LABELS[p.hand], {'width': 84}),
            ('track', track, {'width': 140}),
            ('playback', _PLAYBACK_LABELS[p.playback], {'width': 116}),
            ('tempo-', '-', {'enabled': timing}),
            ('tempo', f'{round(app.tempo_scale * 100)}%  ({bpm} BPM)',
             {'width': 112, 'enabled': timing}),
            ('tempo+', '+', {'enabled': timing}),
            ('count_in', 'Count-in', {'selected': timing and p.count_in, 'enabled': timing,
                                      'width': 68}),
            ('loop', 'Loop', {'selected': p.looping, 'width': 48}),
            ('first-', '-', {'enabled': p.looping}),
            ('first', f'from {p.loop_first + 1}', {'width': 62, 'enabled': p.looping}),
            ('first+', '+', {'enabled': p.looping}),
            ('last-', '-', {'enabled': p.looping}),
            ('last', f'to {p.loop_last + 1}', {'width': 50, 'enabled': p.looping}),
            ('last+', '+', {'enabled': p.looping}),
        ]

    def _layout(self, rect, app) -> tuple[dict[str, Button], pygame.Rect]:
        '''Controls by id, wrapped onto as many rows as they need, and the area left
        for the highway.
        '''
        left, right = rect.x + HANDLE_W + _GAP, rect.right - _GAP
        x, y = left, rect.y + _GAP
        buttons = {}
        for cid, text, opts in self._controls(app):
            w = opts.get('width', 22)
            # A stepper's "-" brings its value and "+" along to the next row.
            group = w if not cid.endswith('-') else 22 + 112 + 22
            if x > left and x + group > right:
                x, y = left, y + CONTROL_H + _GAP
            button = Button((x, y, w, CONTROL_H), text)
            button.enabled = opts.get('enabled', True)
            button.selected = opts.get('selected', False)
            buttons[cid] = button
            joined = cid.endswith('-') or cid + '+' in ('tempo+', 'first+', 'last+')
            x += w + (2 if joined else _GAP)
        top = y + CONTROL_H + _GAP
        return buttons, pygame.Rect(rect.x + HANDLE_W, top, rect.width - HANDLE_W,
                                    max(0, rect.bottom - top))

    def handle_event(self, event, rect, app) -> bool:
        if (event.type != pygame.MOUSEBUTTONDOWN or event.button != 1
                or not rect.collidepoint(event.pos) or not app.loaded):
            return False
        buttons, _ = self._layout(rect, app)
        for cid, button in buttons.items():
            if button.rect.collidepoint(event.pos):
                if button.enabled:
                    self._activate(cid, app)
                elif cid.startswith(('tempo', 'count_in')):
                    app.notify('Practice tempo and count-in need the sequencer: '
                               'choose it in the Audio menu.')
                break
        return True

    def _activate(self, cid: str, app) -> None:
        p = app.practice
        if cid == 'hand':
            app.change_practice(hand=_cycle(HANDS, p.hand))
        elif cid == 'track':
            app.change_practice(track=_cycle([None, *sorted(p.tracks)], p.track))
        elif cid == 'playback':
            app.change_practice(playback=_cycle(PLAYBACK, p.playback))
        elif cid == 'tempo':
            app.change_practice(tempo_percent=100)
        elif cid in ('tempo-', 'tempo+'):
            step = TEMPO_STEP if cid == 'tempo+' else -TEMPO_STEP
            app.change_practice(tempo_percent=p.tempo_percent + step)
        elif cid == 'count_in':
            app.change_practice(count_in=not p.count_in)
        elif cid == 'loop':
            if p.looping:
                app.change_practice(looping=False)
            elif p.loop_first == p.loop_last == 0:   # not chosen yet: from here on
                here = p.measure_at(app.elapsed)
                app.change_practice(looping=True, loop_first=here, loop_last=here + 3)
            else:
                app.change_practice(looping=True)
        elif cid in ('first', 'last'):   # move it to the playhead
            app.change_practice(**{f'loop_{cid}': p.measure_at(app.elapsed)})
        else:
            name = 'loop_' + cid[:-1]
            app.change_practice(**{name: getattr(p, name) + (1 if cid[-1] == '+' else -1)})

    # ── Rendering ────────────────────────────────────────────────────────

    def draw(self, screen, rect, app, fonts, settings) -> None:
        pal = self.get_pal(settings)
        prev_clip = screen.get_clip()
        screen.set_clip(rect.clip(prev_clip))
        pygame.draw.rect(screen, pal['props_bg'], rect)
        draw_handle(screen, rect.x, rect.y, rect.height, pal)
        if app.loaded:
            buttons, highway = self._layout(rect, app)
            for button in buttons.values():
                button.update(pygame.mouse.get_pos())
                button.draw(screen, fonts['normal'], pal)
            if highway.height > 0:
                screen.set_clip(highway.clip(rect).clip(prev_clip))
                self._draw_highway(screen, highway, app, fonts, pal)
                self._draw_score(screen, highway, app, fonts['normal'], pal)
        screen.set_clip(prev_clip)

    def _draw_highway(self, screen, area, app, fonts, pal) -> None:
        pygame.draw.rect(screen, pal['practice_bg'], area)
        for note in range(FIRST_NOTE, LAST_NOTE + 1):
            if is_black(note):
                x, w = key_span(note, area.x, area.width)
                pygame.draw.rect(screen, pal['practice_lane'], (x, area.y, w, area.height))

        now = app.heard_elapsed
        line_y = area.y + int(area.height * LINE_RATIO)
        pps = (line_y - area.y) / AHEAD_S
        below_s = (area.bottom - line_y) / pps

        for start, end, shift in self._sections(app, now):
            def y_of(t):
                return line_y - (t + shift - now) * pps   # noqa: B023
            lo, hi = max(start, now - shift - below_s), min(end, now - shift + AHEAD_S)
            if lo < hi:
                self._draw_barlines(screen, area, app, fonts, pal, y_of, lo, hi)
                self._draw_notes(screen, area, app, pal, y_of, lo, hi, start, end,
                                 upcoming=shift > 0)

        pygame.draw.line(screen, pal['practice_line'], (area.x, line_y), (area.right, line_y), 2)

    @staticmethod
    def _sections(app, now) -> list[tuple[float, float, float]]:
        '''(start, end, shift): stretches of the song to draw, `shift` seconds later
        than they are. A loop's coming repeats follow on from its end.
        '''
        inf = float('inf')
        loop = app.practice.loop_seconds
        if not loop or now >= loop[1]:
            return [(-inf, inf, 0.0)]
        sections = [(-inf, loop[1], 0.0)]
        shift = length = loop[1] - loop[0]
        while loop[0] + shift < now + AHEAD_S:
            sections.append((*loop, shift))
            shift += length
        return sections

    @staticmethod
    def _draw_barlines(screen, area, app, fonts, pal, y_of, lo, hi) -> None:
        for n, t in app.measure_times:
            if lo <= t < hi:
                y = int(y_of(t))
                pygame.draw.line(screen, pal['measure'], (area.x, y), (area.right, y))
                label = fonts['small'].render(str(n + 1), True, pal['text_dim'])
                screen.blit(label, (area.x + 3, y - label.get_height()))

    def _draw_notes(self, screen, area, app, pal, y_of, lo, hi, start, end, upcoming) -> None:
        p = app.practice
        if self._notes_id is not p.notes:
            self._notes_id = p.notes
            self._starts = [n[0] for n in p.notes]
            self._longest = max((n[1] - n[0] for n in p.notes), default=0.0)
        first = bisect.bisect_left(self._starts, max(start, lo - self._longest) - 1e-6)
        last = bisect.bisect_left(self._starts, hi)
        mine, others = [], []
        for item in p.notes[first:last]:
            if item[1] >= lo and FIRST_NOTE <= item[2] <= LAST_NOTE:
                if p.is_mine(item[3], item[4]):
                    mine.append(item)
                elif p.track is not None or item[3] in app.enabled_tracks:
                    others.append(item)
        for items, is_mine in ((others, False), (mine, True)):
            for s, e, note, _tid, hand in items:
                color = pal['practice_other']
                if is_mine:
                    color = pal['practice_right' if hand == 'right' else 'practice_left']
                    state = None if upcoming else p.note_state(s, note)
                    if state == 'hit':
                        color = pal['practice_hit']
                    elif state == 'missed':
                        color = pal['practice_miss']
                x, w = key_span(note, area.x, area.width)
                top, bottom = y_of(min(e, end)), y_of(s)
                # Leave a gap at the top, so repeated notes stay apart.
                r = pygame.Rect(int(x), int(top) + 1, max(3, int(w)), max(4, int(bottom - top) - 1))
                r = r.clip(area.inflate(0, 40))   # long notes: huge rounded rects are slow
                pygame.draw.rect(screen, color, r, border_radius=3)
                if is_mine:
                    pygame.draw.rect(screen, pal['note_outline'], r, 1, border_radius=3)

    @staticmethod
    def _draw_score(screen, area, app, font, pal) -> None:
        p = app.practice
        score = p.score
        parts = []
        if p.loop_seconds:
            parts.append(f'Pass {p.pass_number}')
        if score.percent is None:
            parts.append('Play along to be scored')
        else:
            parts.append(f'{score.percent}%')
            parts.append(f'{score.hits} hit, {score.missed} missed, {score.wrong} wrong')
            if score.hits:
                ms = round(score.mean_error_s * 1000)
                parts.append(f'on average {abs(ms)} ms {"late" if ms > 0 else "early"}'
                             if ms else 'on time')
        if p.last_score is not None and p.last_score.percent is not None:
            parts.append(f'last pass {p.last_score.percent}%')
        text = font.render('   ·   '.join(parts), True, pal['props_text'])
        box = pygame.Rect(0, area.y + 6, text.get_width() + 20, text.get_height() + 8)
        box.right = area.right - 8
        pygame.draw.rect(screen, pal['props_bg'], box, border_radius=5)
        pygame.draw.rect(screen, pal['props_sep'], box, 1, border_radius=5)
        screen.blit(text, (box.x + 10, box.y + 4))
