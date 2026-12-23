"""Отдельные карты рельефа и встроенные шаблоны.

Файл карты хранит сетку, клетки рельефа и необязательный фон. Стороны боя
в файл не попадают: загрузка накладывает местность на текущую стычку.
"""
from __future__ import annotations

import json
import os

from battle_map_model import BattleMap
from terrain import KINDS, canon_kind

MAP_KIND = 'dnd-terrain-map'
MAP_VERSION = 1
MIN_SIZE = 4
MAX_SIZE = 80


def _clamp_size(value, fallback):
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = int(fallback)
    return max(MIN_SIZE, min(MAX_SIZE, number))


def _terrain_records(raw):
    records = []
    seen = set()
    for item in raw or ():
        if isinstance(item, dict):
            x, y, kind = item.get('x'), item.get('y'), item.get('kind')
        elif item and len(item) >= 3:
            x, y, kind = item[0], item[1], item[2]
        else:
            continue
        cleaned = canon_kind(kind)
        if cleaned is None:
            continue
        try:
            ix, iy = int(x), int(y)
        except (TypeError, ValueError):
            continue
        if (ix, iy) in seen:
            records = [row for row in records if (row[0], row[1]) != (ix, iy)]
        seen.add((ix, iy))
        records.append([ix, iy, cleaned])
    records.sort(key=lambda row: (row[1], row[0], row[2]))
    return records


def normalize_map(data, *, name=None):
    """Проверяет словарь карты. Бросает ValueError, если это не карта рельефа."""
    if not isinstance(data, dict):
        raise ValueError('Файл карты должен быть объектом JSON.')
    kind = data.get('kind') or data.get('type')
    if kind not in (None, MAP_KIND, 'terrain-map', 'map'):
        raise ValueError('Это не файл карты рельефа.')
    if kind is None and 'terrain' not in data and 'width' not in data:
        raise ValueError('В файле нет сетки и рельефа.')
    width = _clamp_size(data.get('width'), 24)
    height = _clamp_size(data.get('height'), 16)
    terrain = []
    for x, y, cell_kind in _terrain_records(data.get('terrain')):
        if 0 <= x < width and 0 <= y < height:
            terrain.append([x, y, cell_kind])
    background = data.get('background')
    bg_path = None
    bg_mode = None
    if isinstance(background, dict):
        bg_path = background.get('path') or None
        bg_mode = background.get('mode') or None
    elif isinstance(background, str) and background.strip():
        bg_path = background.strip()
    title = str(data.get('name') or name or 'Карта рельефа').strip() or 'Карта рельефа'
    return {
        'kind': MAP_KIND,
        'version': int(data.get('version') or MAP_VERSION),
        'name': title,
        'width': width,
        'height': height,
        'terrain': terrain,
        'background': None if not bg_path else {'path': bg_path, 'mode': bg_mode},
    }


def capture_map(battle_map, *, name=None, background_path=None, background_mode=None):
    """Снимок текущей местности без сторон и токенов."""
    if battle_map is None:
        battle_map = BattleMap(24, 16)
    payload = {
        'kind': MAP_KIND,
        'version': MAP_VERSION,
        'name': str(name or 'Карта рельефа'),
        'width': int(battle_map.width),
        'height': int(battle_map.height),
        'terrain': battle_map.terrain_records(),
        'background': None,
    }
    if background_path:
        payload['background'] = {
            'path': background_path,
            'mode': background_mode,
        }
    return payload


def save_map(path, payload):
    data = normalize_map(payload, name=payload.get('name') if isinstance(payload, dict) else None)
    folder = os.path.dirname(os.path.abspath(path))
    if folder:
        os.makedirs(folder, exist_ok=True)
    with open(path, 'w', encoding='utf-8') as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
    return data


def load_map(path):
    with open(path, 'r', encoding='utf-8') as handle:
        data = json.load(handle)
    return normalize_map(data)


def apply_map(battle_map, sides, payload):
    """Накладывает карту на текущий бой. Состав сторон не меняется."""
    data = normalize_map(payload)
    if battle_map is None:
        battle_map = BattleMap(data['width'], data['height'])
    else:
        battle_map.resize(data['width'], data['height'])
        battle_map.clear_terrain()
    battle_map.load_terrain(data['terrain'])
    battle_map.reseat_sides(sides)
    return battle_map, data


def _fill(width, height, painter):
    battle_map = BattleMap(width, height)
    painter(battle_map)
    return battle_map.terrain_records()


def _rect_walls(battle_map, x0, y0, x1, y1, gaps=()):
    gaps = set(gaps)
    for x in range(x0, x1 + 1):
        if (x, y0) not in gaps:
            battle_map.set_terrain(x, y0, 'wall')
        if (x, y1) not in gaps:
            battle_map.set_terrain(x, y1, 'wall')
    for y in range(y0, y1 + 1):
        if (x0, y) not in gaps:
            battle_map.set_terrain(x0, y, 'wall')
        if (x1, y) not in gaps:
            battle_map.set_terrain(x1, y, 'wall')


def _paint_open(battle_map):
    del battle_map


def _paint_tavern(battle_map):
    w, h = battle_map.width, battle_map.height
    _rect_walls(battle_map, 0, 0, w - 1, h - 1, gaps={(w // 2, h - 1), (w // 2 - 1, h - 1)})
    for x in (4, 8, 12, 16):
        for y in (4, 8):
            if 0 < x < w - 1 and 0 < y < h - 1:
                battle_map.set_terrain(x, y, 'total')
    for x in range(2, min(8, w - 2)):
        battle_map.set_terrain(x, 2, 'half')
    for x in range(2, w - 2):
        if battle_map.terrain_at(x, h - 3) is None:
            battle_map.set_terrain(x, h - 3, 'difficult')


def _paint_forest(battle_map):
    w, h = battle_map.width, battle_map.height
    cx, cy = w // 2, h // 2
    for y in range(h):
        for x in range(w):
            dx, dy = x - cx, y - cy
            dist2 = dx * dx + dy * dy
            edge = x < 2 or y < 2 or x >= w - 2 or y >= h - 2
            if dist2 <= 10:
                continue
            if (x * 3 + y * 5) % 7 == 0:
                battle_map.set_terrain(x, y, 'total')
            elif edge or (x + y) % 3 == 0:
                battle_map.set_terrain(x, y, 'difficult')
            elif (x * y) % 11 == 0:
                battle_map.set_terrain(x, y, 'half')


def _paint_bridge(battle_map):
    w, h = battle_map.width, battle_map.height
    mid = h // 2
    for y in range(h):
        for x in range(w):
            on_bridge = mid - 1 <= y <= mid + 1
            bank = x < 3 or x >= w - 3
            if on_bridge or bank:
                continue
            battle_map.set_terrain(x, y, 'water')
    for x in range(3, w - 3):
        battle_map.set_terrain(x, mid - 2, 'wall')
        battle_map.set_terrain(x, mid + 2, 'wall')
    battle_map.set_terrain(2, mid, 'half')
    battle_map.set_terrain(w - 3, mid, 'half')


def _paint_ruins(battle_map):
    w, h = battle_map.width, battle_map.height
    _rect_walls(battle_map, 1, 1, w - 2, h - 2,
                gaps={(w // 2, 1), (w // 2, h - 2), (1, h // 2), (w - 2, h // 2)})
    for x, y in ((4, 4), (5, 4), (4, 5), (w - 6, 4), (w - 5, 5),
                 (4, h - 6), (w - 6, h - 6), (w - 5, h - 6)):
        if 0 <= x < w and 0 <= y < h:
            battle_map.set_terrain(x, y, 'wall')
    for x in range(7, w - 7):
        battle_map.set_terrain(x, h // 2, 'half')
    for y in range(5, h - 5):
        if battle_map.terrain_at(w // 2, y) is None:
            battle_map.set_terrain(w // 2, y, 'three_quarters')
    for x, y in ((6, 6), (w - 7, 6), (6, h - 7), (w - 7, h - 7)):
        battle_map.set_terrain(x, y, 'difficult')


def _paint_dungeon(battle_map):
    w, h = battle_map.width, battle_map.height
    for y in range(h):
        for x in range(w):
            battle_map.set_terrain(x, y, 'wall')
    # Коридор по центру и две комнаты по краям.
    mid = h // 2
    for x in range(1, w - 1):
        for y in range(mid - 1, mid + 2):
            battle_map.set_terrain(x, y, None)
    for y in range(2, h - 2):
        for x in range(2, 7):
            battle_map.set_terrain(x, y, None)
        for x in range(w - 7, w - 2):
            battle_map.set_terrain(x, y, None)
    for x in range(3, 6):
        battle_map.set_terrain(x, 3, 'half')
        battle_map.set_terrain(w - 4 - (x - 3), h - 4, 'difficult')
    battle_map.set_terrain(w // 2, mid, 'total')


TEMPLATES = (
    {
        'id': 'open_field',
        'name': 'Открытое поле',
        'width': 24,
        'height': 16,
        'painter': _paint_open,
        'hint': 'Пустая сетка без укрытий.',
    },
    {
        'id': 'tavern',
        'name': 'Таверна с колоннами',
        'width': 20,
        'height': 14,
        'painter': _paint_tavern,
        'hint': 'Зал со стенами, колоннами и стойкой.',
    },
    {
        'id': 'forest',
        'name': 'Лесная поляна',
        'width': 24,
        'height': 16,
        'painter': _paint_forest,
        'hint': 'Поляна, деревья и трудная местность.',
    },
    {
        'id': 'bridge',
        'name': 'Мост через реку',
        'width': 24,
        'height': 12,
        'painter': _paint_bridge,
        'hint': 'Узкий мост, вода по сторонам, перила.',
    },
    {
        'id': 'ruins',
        'name': 'Руины арены',
        'width': 22,
        'height': 16,
        'painter': _paint_ruins,
        'hint': 'Обломки стен, укрытия и открытый центр.',
    },
    {
        'id': 'dungeon',
        'name': 'Подземелье с коридором',
        'width': 24,
        'height': 14,
        'painter': _paint_dungeon,
        'hint': 'Две комнаты и узкий коридор.',
    },
)


def template_list():
    return [
        {'id': item['id'], 'name': item['name'], 'hint': item['hint'],
         'width': item['width'], 'height': item['height']}
        for item in TEMPLATES
    ]


def template_map(template_id):
    for item in TEMPLATES:
        if item['id'] == template_id:
            terrain = _fill(item['width'], item['height'], item['painter'])
            return normalize_map({
                'kind': MAP_KIND,
                'name': item['name'],
                'width': item['width'],
                'height': item['height'],
                'terrain': terrain,
            })
    raise KeyError(f'Нет шаблона карты {template_id!r}')


def known_kinds():
    return tuple(KINDS)
