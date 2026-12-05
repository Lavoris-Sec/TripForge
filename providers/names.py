"""Short display names while keeping the publisher's link available."""

import re

SUFFIX = re.compile(r"\b(?:отзывы|рейтинг|цены|фото|адрес|карта|часы работы|официальный сайт|"
                    r"бронирование|купить билет|travel|tripadvisor|yandex|relax|slivki)\b", re.I)


def short_name(title, limit=72):
    title = " ".join(title.split())
    segments = re.split(r"\s+[—–-]\s+|\s*\|\s*", title)
    if len(segments) > 1:
        selected = [segments[0]]
        for part in segments[1:]:
            if SUFFIX.search(part):
                break
            selected.append(part)
        title = " — ".join(selected)
    if len(title) > limit:
        head = title[:limit - 1]
        title = (head.rsplit(" ", 1)[0] if " " in head and len(head.rsplit(" ", 1)[0]) > limit // 2 else head) + "…"
    return title
