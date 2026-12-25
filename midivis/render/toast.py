'''Shows App.notice (see App.notify) near the bottom of the window for a while.'''
from __future__ import annotations

import time

import pygame

DURATION_S = 10.0
_PAD = 10


def draw(screen, font, pal: dict, app) -> None:
    if not app.notice or time.monotonic() - app.notice_time > DURATION_S:
        return
    lines = _wrap(font, app.notice, screen.get_width() - 80)
    w = max(font.size(line)[0] for line in lines) + 2 * _PAD
    h = len(lines) * font.get_linesize() + 2 * _PAD
    box = pygame.Rect((screen.get_width() - w) // 2, screen.get_height() - h - 50, w, h)
    pygame.draw.rect(screen, pal['drop_bg'], box, border_radius=5)
    pygame.draw.rect(screen, pal['props_warning'], box, 1, border_radius=5)
    for i, line in enumerate(lines):
        screen.blit(font.render(line, True, pal['menu_text']),
                    (box.x + _PAD, box.y + _PAD + i * font.get_linesize()))


def _wrap(font, text: str, max_w: int) -> list[str]:
    lines = ['']
    for word in text.split():
        candidate = f'{lines[-1]} {word}'.strip()
        if lines[-1] and font.size(candidate)[0] > max_w:
            lines.append(word)
        else:
            lines[-1] = candidate
    return lines
