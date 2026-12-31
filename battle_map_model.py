"""Модель поля боя с учётом размера существ. Без привязки к интерфейсу.

Занятость хранится в ПОЛУКЛЕТКАХ (2,5 фт): крошечный занимает 1 полуклетку,
средний 2×2, большой 4×4, огромный 6×6, громадный 8×8. Позиция — якорь (левый
верхний угол пятна) в клетках, допускается шаг 0,5 для крошечных.

Дистанция считается между краями пятен, поэтому огромный тролль достаёт дальше
от своего края, а не от центра клетки. Трупы по-прежнему прозрачны для движения.

Рельеф — словарь клеток. Пустая карта ведёт себя как раньше: поиск пути
равномерный, укрытия нет. Стены обходятся, трудная местность и вода стоят
вдвое дороже, укрытие считается по углам клеток.
"""
import heapq
import math
import random

from creature_size import size_cells, size_label, size_space, half_cells
from rng_channel import active as _active_rng
from terrain import (BLOCKS_MOVE, COVER_BONUS, COVER_NONE, COVER_TOTAL, DIFFICULT,
                     OPAQUE, SIGHT_KINDS, canon_kind, cover_against, cover_from_point,
                     occupied_squares, point_blocked)


def _rng():
    """Кости расстановки и обхода. В пакете это генератор боя, иначе random."""
    return _active_rng(random)


def _clean(v):
    v = v / 2.0
    return int(v) if float(v).is_integer() else v


class BattleMap:
    """Сетка клеток, пятна существ и маршруты с учётом габаритов."""

    def __init__(self, width=24, height=16):
        self.width = int(width)
        self.height = int(height)
        self.positions = {}      # id(enemy) -> (x, y) в клетках
        self._enemies = {}       # id(enemy) -> enemy
        self.cell_map = {}       # (int x, int y) -> enemy (якорь, для совместимости)
        self._occ = {}           # (hx, hy) полуклетки -> enemy
        self._terrain = {}       # (x, y) клетка 5 фт -> тип рельефа
        self._sight_stamp = 0
        self._cover_cache = {}
        self._reach_cache = {}
        self._body_cache = {}
        self._pair_cache = {}
        self._squares_cache = None
        self._owners = {}
        self._alive_tuple = None

    # ---------- габариты ----------
    @staticmethod
    def span_of(enemy):
        return half_cells(getattr(enemy, 'size', None))

    @staticmethod
    def cells_of(enemy):
        return size_cells(getattr(enemy, 'size', None))

    def footprint(self, enemy):
        """(x, y, cells) пятна существа или None, если оно не на карте."""
        p = self.get_pos(enemy)
        if p is None:
            return None
        return (p[0], p[1], self.cells_of(enemy))

    def _anchor_h(self, enemy):
        p = self.positions.get(id(enemy))
        if p is None:
            return None
        return (int(round(p[0] * 2)), int(round(p[1] * 2)))

    def _fits(self, hx, hy, n):
        return (0 <= hx and 0 <= hy
                and hx + n <= self.width * 2 and hy + n <= self.height * 2)

    def _area_free(self, hx, hy, n, ignore_id=None, ignore_walls=False):
        if not self._fits(hx, hy, n):
            return False
        if not ignore_walls and self._terrain_blocks(hx, hy, n):
            return False
        for yy in range(hy, hy + n):
            for xx in range(hx, hx + n):
                occ = self._occ.get((xx, yy))
                if occ is None or id(occ) == ignore_id or not occ.alive:
                    continue
                return False
        return True

    @staticmethod
    def _gap_h(pa, na, pb, nb):
        gx = max(0, pa[0] - (pb[0] + nb), pb[0] - (pa[0] + na))
        gy = max(0, pa[1] - (pb[1] + nb), pb[1] - (pa[1] + na))
        return max(gx, gy)

    @staticmethod
    def _distance_from_gap(gap_h):
        """Футы между краями пятен. gap=0 (пятна соседи) → 5 фт.

        Та же формула, что у distance_ft: (gap + 2) * 2.5. Сравнивать сам gap
        с reach в полуклетках нельзя: reach 5 фт — это 2 полуклетки, но в них
        уже сидит эта «+2», и мили останавливались на gap=2 (10 фт).
        """
        return (gap_h + 2) * 2.5

    def _within_reach(self, gap_h, reach_ft):
        return self._distance_from_gap(gap_h) <= float(reach_ft) + 1e-9

    # ---------- занятость ----------
    def cell_free(self, x, y, ignore_id=None, cells=None, enemy=None, ignore_walls=False):
        """Свободно ли место под пятно. enemy задаёт габариты, cells — явно.

        ignore_walls=True разрешает встать на стену. Чужие живые по-прежнему занимают клетку.
        """
        if enemy is not None:
            n = self.span_of(enemy)
        elif cells is not None:
            n = max(1, int(round(cells * 2)))
        else:
            n = 2
        return self._area_free(int(round(x * 2)), int(round(y * 2)), n, ignore_id,
                               ignore_walls=ignore_walls)

    def _drop_sight_cache(self):
        """Позиции или рельеф изменились — старые линии обзора больше не годны."""
        self._sight_stamp += 1
        self._cover_cache.clear()
        self._reach_cache.clear()
        self._pair_cache.clear()
        self._squares_cache = None

    def unplace(self, enemy):
        eid = id(enemy)
        for key, occ in list(self._occ.items()):
            if occ is enemy:
                self._occ.pop(key, None)
        for key, occ in list(self.cell_map.items()):
            if occ is enemy:
                self.cell_map.pop(key, None)
        self.positions.pop(eid, None)
        self._enemies.pop(eid, None)
        self._body_cache.pop(eid, None)
        self._drop_sight_cache()

    def place(self, enemy, x, y):
        self.unplace(enemy)
        hx, hy = int(round(x * 2)), int(round(y * 2))
        n = self.span_of(enemy)
        for yy in range(hy, hy + n):
            for xx in range(hx, hx + n):
                self._occ[(xx, yy)] = enemy
        pos = (_clean(hx), _clean(hy))
        self.positions[id(enemy)] = pos
        self._enemies[id(enemy)] = enemy
        self.cell_map[(hx // 2, hy // 2)] = enemy
        enemy.pos = pos
        self._watch(enemy)

    def _watch(self, enemy):
        """Смерть и лечение меняют, закрывает ли тело обзор. Карта слушает сама."""
        if getattr(enemy, 'attach', None) is None:
            return
        if not any(observer is self for observer in enemy._observers):
            enemy.attach(self)

    def update(self, subject):
        self._body_cache.pop(id(subject), None)
        self._drop_sight_cache()

    def get_pos(self, enemy):
        return self.positions.get(id(enemy))

    def enemy_at(self, x, y):
        return self._occ.get((int(x * 2), int(y * 2)))

    def distance_ft(self, a, b):
        """Расстояние между краями пятен в футах (соседи = 5 фт)."""
        pa, pb = self._anchor_h(a), self._anchor_h(b)
        if pa is None or pb is None:
            return 0.0
        return self._distance_from_gap(
            self._gap_h(pa, self.span_of(a), pb, self.span_of(b)))

    # ---------- рельеф ----------
    def has_terrain(self):
        return bool(self._terrain)

    def affects_sight(self):
        return any(kind in SIGHT_KINDS for kind in self._terrain.values())

    def terrain_at(self, x, y):
        return self._terrain.get((int(x), int(y)))

    def set_terrain(self, x, y, kind):
        """kind=None или «ластик» снимает клетку. За границей карты ничего не пишет."""
        ix, iy = int(x), int(y)
        if not (0 <= ix < self.width and 0 <= iy < self.height):
            return
        cleaned = canon_kind(kind)
        if cleaned is None:
            if self._terrain.pop((ix, iy), None) is not None:
                self._drop_sight_cache()
            return
        if self._terrain.get((ix, iy)) == cleaned:
            return
        self._terrain[(ix, iy)] = cleaned
        self._drop_sight_cache()

    def paint_terrain(self, cells, kind):
        for cell in cells or ():
            self.set_terrain(cell[0], cell[1], kind)

    def clear_terrain(self):
        if not self._terrain:
            return
        self._terrain.clear()
        self._drop_sight_cache()

    def terrain_records(self):
        """Список [x, y, тип] для JSON. Пустой рельеф — пустой список."""
        return [[x, y, kind] for (x, y), kind in sorted(self._terrain.items())]

    def load_terrain(self, records):
        self._terrain.clear()
        for item in records or ():
            if isinstance(item, dict):
                self.set_terrain(item.get('x'), item.get('y'), item.get('kind'))
                continue
            if not item or len(item) < 3:
                continue
            self.set_terrain(item[0], item[1], item[2])

    def copy_terrain_from(self, other):
        if other is None:
            return
        for (x, y), kind in getattr(other, '_terrain', {}).items():
            if 0 <= x < self.width and 0 <= y < self.height:
                self._terrain[(x, y)] = kind

    def resize(self, width, height):
        """Меняет размер сетки. Рельеф за новой границей снимается."""
        self.width = max(1, int(width))
        self.height = max(1, int(height))
        dropped = False
        for cell in list(self._terrain):
            if not (0 <= cell[0] < self.width and 0 <= cell[1] < self.height):
                self._terrain.pop(cell, None)
                dropped = True
        if dropped:
            self._drop_sight_cache()
        else:
            self._drop_sight_cache()

    def nearest_free(self, enemy, x, y, ignore_walls=False):
        """Ближайшая клетка, куда встанет пятно. None, если места нет."""
        def snap(value):
            return round(float(value) * 2) / 2

        x, y = snap(x), snap(y)
        if self.cell_free(x, y, enemy=enemy, ignore_walls=ignore_walls):
            return x, y
        limit = max(self.width, self.height) * 2
        for radius in range(1, limit + 1):
            for dx in range(-radius, radius + 1):
                for dy in range(-radius, radius + 1):
                    if max(abs(dx), abs(dy)) != radius:
                        continue
                    nx, ny = snap(x + dx * 0.5), snap(y + dy * 0.5)
                    if self.cell_free(nx, ny, enemy=enemy, ignore_walls=ignore_walls):
                        return nx, ny
        return None

    def reseat_sides(self, sides):
        """После смены размера или рельефа ставит токены обратно на карту.

        Клетка зажимается в новые границы. Если место занято стеной или другим
        существом, ищется ближайшая свободная клетка.
        """
        records = []
        for side in sides or ():
            for enemy in side or ():
                pos = self.get_pos(enemy)
                if pos is None:
                    pos = getattr(enemy, 'pos', None)
                if pos is None:
                    continue
                records.append((enemy, (float(pos[0]), float(pos[1]))))
                self.unplace(enemy)
        for enemy, pos in records:
            span = float(self.cells_of(enemy) or 1)
            max_x = max(0.0, self.width - span)
            max_y = max(0.0, self.height - span)
            x = min(max(0.0, pos[0]), max_x)
            y = min(max(0.0, pos[1]), max_y)
            spot = self.nearest_free(enemy, x, y)
            if spot is None:
                spot = self.nearest_free(enemy, x, y, ignore_walls=True)
            if spot is None:
                enemy.pos = None
                continue
            self.place(enemy, spot[0], spot[1])
        return records

    def _cells_of_anchor(self, hx, hy, n):
        cells = set()
        for yy in range(hy, hy + n):
            for xx in range(hx, hx + n):
                cells.add((xx // 2, yy // 2))
        return cells

    def _terrain_blocks(self, hx, hy, n):
        if not self._terrain:
            return False
        for cell in self._cells_of_anchor(hx, hy, n):
            if self._terrain.get(cell) in BLOCKS_MOVE:
                return True
        return False

    def _footprint_difficult(self, hx, hy, n):
        if not self._terrain:
            return False
        for cell in self._cells_of_anchor(hx, hy, n):
            if self._terrain.get(cell) in DIFFICULT:
                return True
        return False

    def _enter_cost(self, hx, hy, n):
        """Футы за шаг в этот якорь. Крошечный шагает на 2,5, остальные на 5.
        Трудная клетка в пятне удваивает шаг."""
        base = 2.5 if n == 1 else 5
        if self._footprint_difficult(hx, hy, n):
            return base * 2
        return base

    def _sync_alive(self):
        """Смерть без notify() тоже сбрасывает кэш: сравниваем флаги живых."""
        sig = tuple(getattr(enemy, 'alive', False) for enemy in self._enemies.values())
        if sig == self._alive_tuple:
            return
        self._alive_tuple = sig
        self._cover_cache.clear()
        self._reach_cache.clear()
        self._pair_cache.clear()
        self._squares_cache = None

    def _body_squares(self, enemy):
        """Клетки пятна. Повтор с той же позицией не пересчитывает размер."""
        pos = self.get_pos(enemy)
        if not pos:
            return ()
        size = self.cells_of(enemy)
        cached = self._body_cache.get(id(enemy))
        if cached is not None and cached[0] == pos and cached[1] == size:
            return cached[2]
        squares = tuple(occupied_squares(pos, size))
        self._body_cache[id(enemy)] = (pos, size, squares)
        return squares

    def _living_squares(self):
        if self._squares_cache is not None:
            return self._squares_cache
        squares = set()
        owners = {}
        for enemy in self._enemies.values():
            if not getattr(enemy, 'alive', False):
                continue
            cells = self._body_squares(enemy)
            owners[id(enemy)] = cells
            squares.update(cells)
        self._owners = owners
        self._squares_cache = squares
        return squares

    def _creature_cells(self, attacker, target):
        self._sync_alive()
        key = (id(attacker), id(target))
        hit = self._pair_cache.get(key)
        if hit is not None:
            return hit
        self._living_squares()
        cells = set(self._squares_cache)
        for who in (attacker, target):
            extra = self._owners.get(id(who))
            if extra:
                cells.difference_update(extra)
        self._pair_cache[key] = cells
        return cells

    def cover_between(self, attacker, target, creatures=False, origin=None):
        """Укрытие target от attacker. origin — якорь атакующего, если он ещё не встал."""
        if not self._terrain and not creatures:
            return COVER_NONE
        if origin is None:
            origin = self.get_pos(attacker)
        dest = self.get_pos(target)
        if origin is None or dest is None:
            return COVER_NONE
        self._sync_alive()
        key = (id(attacker), id(target), origin, dest, bool(creatures))
        cached = self._cover_cache.get(key)
        if cached is not None:
            return cached
        others = self._creature_cells(attacker, target) if creatures else ()
        result = cover_against(
            origin, self.cells_of(attacker), dest, self.cells_of(target),
            self._terrain, others)
        self._cover_cache[key] = result
        return result

    def combat_cover(self, attacker, target):
        """Укрытие для броска. На карте без рельефа всегда «нет», чтобы старые
        бои не меняли попадания из-за существ на линии."""
        if not self._terrain:
            return COVER_NONE
        return self.cover_between(attacker, target, creatures=True)

    def cover_bonus(self, attacker, target):
        """(бонус КД, степень). Полное укрытие — бонус None, бить нельзя."""
        cover = self.combat_cover(attacker, target)
        if cover == COVER_TOTAL:
            return None, cover
        return COVER_BONUS[cover], cover

    def cover_from_origin(self, origin, target, attacker=None, creatures=True):
        if not self._terrain and not creatures:
            return COVER_NONE
        dest = self.get_pos(target)
        if dest is None:
            return COVER_NONE
        ignore = ()
        if attacker is not None:
            pos = self.get_pos(attacker)
            if pos is not None:
                ignore = occupied_squares(pos, self.cells_of(attacker))
        others = ()
        if creatures and self._terrain:
            others = self._creature_cells(attacker, target)
        return cover_from_point(
            origin, dest, self.cells_of(target), self._terrain, others, ignore)

    def can_see_point(self, attacker, point):
        if not self.affects_sight():
            return True
        pos = self.get_pos(attacker)
        if pos is None or point is None:
            return True
        return not point_blocked(pos, self.cells_of(attacker), point, self._terrain)

    def reaches_around(self, origin, creature, allowed):
        """Есть ли путь по клеткам области в обход непрозрачных (дыхание за угол)."""
        if origin is None or not self.affects_sight():
            return True
        goals = set(occupied_squares(self.get_pos(creature), self.cells_of(creature)))
        if not goals:
            return False
        opaque = {cell for cell, kind in self._terrain.items() if kind in OPAQUE}
        if goals & opaque and not (goals - opaque):
            return False
        allowed = set(allowed or ())
        start = (int(math.floor(float(origin[0]))), int(math.floor(float(origin[1]))))
        queue = [start]
        seen = {start}
        while queue:
            cx, cy = queue.pop()
            if (cx, cy) in goals:
                return True
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1),
                           (1, 1), (1, -1), (-1, 1), (-1, -1)):
                nxt = (cx + dx, cy + dy)
                if nxt in seen or nxt in opaque:
                    continue
                if nxt not in allowed and nxt not in goals:
                    continue
                seen.add(nxt)
                queue.append(nxt)
        return False

    def _anchor_sees(self, enemy, anchor_h, target):
        if not self.affects_sight():
            return True
        origin = (anchor_h[0] / 2.0, anchor_h[1] / 2.0)
        return self.cover_between(enemy, target, creatures=True, origin=origin) != COVER_TOTAL

    # ---------- расстановка ----------
    def _zone_for(self, side_idx, total):
        w = max(3, self.width // max(1, total))
        x0 = side_idx * w
        x1 = min(self.width, (side_idx + 1) * w) if side_idx < total - 1 else self.width
        return x0, x1

    def _find_any_free(self, n, step):
        for hy in range(0, self.height * 2 - n + 1, step):
            for hx in range(0, self.width * 2 - n + 1, step):
                if self._area_free(hx, hy, n):
                    return hx, hy
        return None

    def _reset(self):
        self.positions.clear()
        self.cell_map.clear()
        self._enemies.clear()
        self._occ.clear()
        self._body_cache.clear()
        self._drop_sight_cache()

    def random_placement(self, sides):
        """Случайно по своей зоне; крупные расселяются первыми."""
        self._reset()
        for i, side in enumerate(sides):
            x0, x1 = self._zone_for(i, len(sides))
            for e in side:
                e.moved_ft = 0
            living = sorted((e for e in side if e.alive), key=lambda e: -self.span_of(e))
            for e in living:
                n = self.span_of(e)
                step = 1 if n == 1 else 2
                cells = [(hx, hy)
                         for hx in range(x0 * 2, x1 * 2 - n + 1, step)
                         for hy in range(0, self.height * 2 - n + 1, step)]
                _rng().shuffle(cells)
                for hx, hy in cells:
                    if self._area_free(hx, hy, n):
                        self.place(e, hx / 2, hy / 2)
                        break
                else:
                    spot = self._find_any_free(n, step)
                    if spot:
                        self.place(e, spot[0] / 2, spot[1] / 2)

    def formation_placement(self, sides):
        """Шеренгами в своей зоне; крупные первыми, чтобы им хватило места."""
        self._reset()
        for i, side in enumerate(sides):
            x0, x1 = self._zone_for(i, len(sides))
            for e in side:
                e.moved_ft = 0
            living = sorted((e for e in side if e.alive), key=lambda e: -self.span_of(e))
            for e in living:
                n = self.span_of(e)
                step = 1 if n == 1 else 2
                spot = None
                for hy in range(0, self.height * 2 - n + 1, step):
                    for hx in range(x0 * 2, x1 * 2 - n + 1, step):
                        if self._area_free(hx, hy, n):
                            spot = (hx, hy)
                            break
                    if spot:
                        break
                if spot is None:
                    spot = self._find_any_free(n, step)
                if spot is None:
                    continue
                self.place(e, spot[0] / 2, spot[1] / 2)

    # ---------- маршруты ----------
    @staticmethod
    def _rebuild(parents, cell):
        path = []
        cur = cell
        while cur is not None:
            path.append((_clean(cur[0]), _clean(cur[1])))
            cur = parents[cur]
        return path[::-1][1:]

    def find_path(self, enemy, target, max_steps, reach_steps=1, reach_ft=None,
                  allow=None, shuffle=True):
        """Маршрут якорей без старта или None.

        Без рельефа — прежний BFS: каждый шаг 5 фт, диагональ не дороже.
        С рельефом — Дейкстра: стена не входит в путь, трудная клетка стоит
        10 фт, остановка там, откуда цель видна и достаётся.
        shuffle=False даёт устойчивый обход: проверка досягаемости не тратит кости.
        """
        if reach_ft is None:
            reach_ft = max(0, int(reach_steps)) * 5
        if not self._terrain:
            return self._find_path_open(
                enemy, target, max_steps, reach_ft, allow, shuffle=shuffle)
        budget = max(0, int(max_steps)) * 5
        return self._find_path_cost(
            enemy, target, budget, reach_ft, allow, shuffle=shuffle)

    def _find_path_open(self, enemy, target, max_steps, reach_ft, allow, shuffle=True):
        start, goal = self._anchor_h(enemy), self._anchor_h(target)
        if start is None or goal is None:
            return None
        n, tn = self.span_of(enemy), self.span_of(target)
        step = 1 if n == 1 else 2
        levels = max(1, int(max_steps * 2) // step)
        if self._within_reach(self._gap_h(start, n, goal, tn), reach_ft):
            return []
        dirs = [(-1, -1), (0, -1), (1, -1), (-1, 0),
                (1, 0), (-1, 1), (0, 1), (1, 1)]
        if shuffle:
            _rng().shuffle(dirs)
        parents = {start: None}
        frontier = [start]
        best, best_gap = start, self._gap_h(start, n, goal, tn)
        for _ in range(levels):
            nxt = []
            for cx, cy in frontier:
                for dx, dy in dirs:
                    nx, ny = cx + dx * step, cy + dy * step
                    if (nx, ny) in parents:
                        continue
                    if not self._area_free(nx, ny, n, ignore_id=id(enemy)):
                        continue
                    if allow is not None and not allow(nx, ny):
                        continue
                    parents[(nx, ny)] = (cx, cy)
                    gap = self._gap_h((nx, ny), n, goal, tn)
                    if self._within_reach(gap, reach_ft):
                        return self._rebuild(parents, (nx, ny))
                    if gap < best_gap:
                        best_gap, best = gap, (nx, ny)
                    nxt.append((nx, ny))
            frontier = nxt
            if not frontier:
                break
        if best == start:
            return None
        return self._rebuild(parents, best)

    def _find_path_cost(self, enemy, target, budget, reach_ft, allow, shuffle):
        """Путь минимальной стоимости. None — ни один шаг не приближает."""
        start, goal = self._anchor_h(enemy), self._anchor_h(target)
        if start is None or goal is None:
            return None
        n, tn = self.span_of(enemy), self.span_of(target)
        step = 1 if n == 1 else 2
        if (self._within_reach(self._gap_h(start, n, goal, tn), reach_ft)
                and self._anchor_sees(enemy, start, target)):
            return []
        dirs = [(-1, -1), (0, -1), (1, -1), (-1, 0),
                (1, 0), (-1, 1), (0, 1), (1, 1)]
        if shuffle:
            _rng().shuffle(dirs)
        parents = {start: None}
        cost = {start: 0}
        heap = [(0, 0, start)]
        tie = 0
        best, best_key = start, (self._gap_h(start, n, goal, tn), 0)
        while heap:
            spent, _order, (cx, cy) = heapq.heappop(heap)
            if spent != cost.get((cx, cy)):
                continue
            if (cx, cy) != start and self._within_reach(
                    self._gap_h((cx, cy), n, goal, tn), reach_ft):
                if self._anchor_sees(enemy, (cx, cy), target):
                    return self._rebuild(parents, (cx, cy))
            for dx, dy in dirs:
                nx, ny = cx + dx * step, cy + dy * step
                if not self._area_free(nx, ny, n, ignore_id=id(enemy)):
                    continue
                if allow is not None and not allow(nx, ny):
                    continue
                new_cost = spent + self._enter_cost(nx, ny, n)
                if new_cost > budget or new_cost >= cost.get((nx, ny), 10 ** 9):
                    continue
                cost[(nx, ny)] = new_cost
                parents[(nx, ny)] = (cx, cy)
                tie += 1
                heapq.heappush(heap, (new_cost, tie, (nx, ny)))
                gap = self._gap_h((nx, ny), n, goal, tn)
                key = (gap, new_cost)
                if key < best_key:
                    best_key, best = key, (nx, ny)
        if best == start:
            return None
        return self._rebuild(parents, best)

    def can_reach_shot(self, enemy, target, speed_ft, reach_ft):
        """Можно ли в этот запас футов встать так, чтобы цель была видна и в досягаемости.

        Кости боя не тратит: порядок обхода фиксированный. Повтор того же
        запроса с теми же позициями берётся из кэша и тоже не бросает кости.
        """
        self._sync_alive()
        moved = int(getattr(enemy, 'moved_ft', 0) or 0)
        key = (id(enemy), id(target), self.get_pos(enemy), self.get_pos(target),
               int(speed_ft), moved, float(reach_ft))
        cached = self._reach_cache.get(key)
        if cached is not None:
            return cached
        result = self._can_reach_shot(enemy, target, speed_ft, reach_ft)
        self._reach_cache[key] = result
        return result

    def _can_reach_shot(self, enemy, target, speed_ft, reach_ft):
        if not self._terrain:
            return True
        if self.get_pos(enemy) is None or self.get_pos(target) is None:
            return True
        if (self.distance_ft(enemy, target) <= float(reach_ft) + 1e-9
                and self.combat_cover(enemy, target) != COVER_TOTAL):
            return True
        budget = max(0, int(speed_ft) - int(getattr(enemy, 'moved_ft', 0) or 0))
        if budget < 5 and self.span_of(enemy) > 1:
            return False
        path = self._find_path_cost(enemy, target, budget, reach_ft, None, shuffle=False)
        if path is None:
            return False
        if not path:
            return self.combat_cover(enemy, target) != COVER_TOTAL
        end = path[-1]
        anchor = (int(round(end[0] * 2)), int(round(end[1] * 2)))
        return self._anchor_sees(enemy, anchor, target) and self._within_reach(
            self._gap_h(anchor, self.span_of(enemy), self._anchor_h(target),
                        self.span_of(target)), reach_ft)

    def can_close_to(self, enemy, target, max_ft, reach_ft, allow=None):
        """Хватит ли оставшейся скорости встать так, чтобы цель доставалась.

        Кости боя не тратит. Уже стоящая в досягаемости цель считается доступной.
        Стены, чужие живые пятна, трудная местность и запрет allow учитываются.
        """
        if self.get_pos(enemy) is None or self.get_pos(target) is None:
            return True
        in_reach = self.distance_ft(enemy, target) <= float(reach_ft) + 1e-9
        visible = (not self.has_terrain()
                   or self.combat_cover(enemy, target) != COVER_TOTAL)
        if in_reach and visible:
            return True
        already = int(getattr(enemy, 'moved_ft', 0) or 0)
        left = max(0, int(max_ft) - already)
        if left < 5 and self.span_of(enemy) > 1:
            return False
        steps = left // 5
        if steps <= 0:
            return False
        path = self.find_path(
            enemy, target, steps, reach_ft=reach_ft, allow=allow, shuffle=False)
        if path is None:
            return False
        if not path:
            return visible
        end = path[-1]
        anchor = (int(round(float(end[0]) * 2)), int(round(float(end[1]) * 2)))
        if not self._within_reach(
                self._gap_h(anchor, self.span_of(enemy), self._anchor_h(target),
                            self.span_of(target)), reach_ft):
            return False
        if self.has_terrain() and not self._anchor_sees(enemy, anchor, target):
            return False
        return True

    def path_cost(self, enemy, path):
        n = self.span_of(enemy)
        total = 0
        for point in path or ():
            hx = int(round(float(point[0]) * 2))
            hy = int(round(float(point[1]) * 2))
            total += self._enter_cost(hx, hy, n)
        return total

    def travel_cost(self, enemy, x, y):
        """Футы до якоря (x, y) с учётом стен и трудной местности. None — пути нет."""
        start = self._anchor_h(enemy)
        if start is None:
            return None
        n = self.span_of(enemy)
        step = 1 if n == 1 else 2
        goal = (int(round(float(x) * 2)), int(round(float(y) * 2)))
        if goal == start:
            return 0
        if not self._area_free(goal[0], goal[1], n, ignore_id=id(enemy)):
            return None
        if not self._terrain:
            return max(abs(goal[0] - start[0]), abs(goal[1] - start[1])) / step * (
                2.5 if n == 1 else 5)
        dirs = ((-1, -1), (0, -1), (1, -1), (-1, 0),
                (1, 0), (-1, 1), (0, 1), (1, 1))
        cost = {start: 0}
        heap = [(0, start)]
        while heap:
            spent, (cx, cy) = heapq.heappop(heap)
            if (cx, cy) == goal:
                return spent
            if spent != cost.get((cx, cy)):
                continue
            for dx, dy in dirs:
                nx, ny = cx + dx * step, cy + dy * step
                if not self._area_free(nx, ny, n, ignore_id=id(enemy)):
                    continue
                new_cost = spent + self._enter_cost(nx, ny, n)
                if new_cost >= cost.get((nx, ny), 10 ** 9):
                    continue
                cost[(nx, ny)] = new_cost
                heapq.heappush(heap, (new_cost, (nx, ny)))
        return None

    def snap_move(self, enemy, x, y):
        """Якорь на сетке шага рядом с кликом и стоимость пути. (None, None) — нельзя."""
        start = self._anchor_h(enemy)
        if start is None:
            return None, None
        n = self.span_of(enemy)
        step = 1 if n == 1 else 2
        hx = int(round(float(x) * 2))
        hy = int(round(float(y) * 2))
        hx = start[0] + ((hx - start[0]) // step) * step
        hy = start[1] + ((hy - start[1]) // step) * step
        if (hx, hy) == start:
            return None, None
        spent = self.travel_cost(enemy, hx / 2.0, hy / 2.0)
        if spent is None:
            return None, None
        return (_clean(hx), _clean(hy)), spent

    def reach_half_cells(self, enemy):
        """Полуклетки, куда существо дотягивается оставшейся скоростью.

        Без рельефа набор совпадает с прежней подсветкой. Со стенами и трудной
        местностью клетка за стеной и слишком дорогой шаг не подсвечиваются.
        """
        pos = self.get_pos(enemy)
        if not pos:
            return set()
        n = self.span_of(enemy)
        step = 1 if n == 1 else 2
        left = max(0, (getattr(enemy, 'speed', 0) or 0) - (getattr(enemy, 'moved_ft', 0) or 0))
        ax, ay = int(round(pos[0] * 2)), int(round(pos[1] * 2))
        if not self._terrain:
            radius_h = int(left // 2.5)
            covered = set()
            for dy in range(-radius_h, radius_h + 1, step):
                for dx in range(-radius_h, radius_h + 1, step):
                    hx, hy = ax + dx, ay + dy
                    if not self._area_free(hx, hy, n, ignore_id=id(enemy)):
                        continue
                    for yy in range(hy, hy + n):
                        for xx in range(hx, hx + n):
                            covered.add((xx, yy))
            return covered
        covered = set()
        cost = {(ax, ay): 0}
        heap = [(0, (ax, ay))]
        dirs = ((-1, -1), (0, -1), (1, -1), (-1, 0),
                (1, 0), (-1, 1), (0, 1), (1, 1))
        while heap:
            spent, (cx, cy) = heapq.heappop(heap)
            if spent != cost.get((cx, cy)):
                continue
            if self._area_free(cx, cy, n, ignore_id=id(enemy)) or (cx, cy) == (ax, ay):
                for yy in range(cy, cy + n):
                    for xx in range(cx, cx + n):
                        covered.add((xx, yy))
            for dx, dy in dirs:
                nx, ny = cx + dx * step, cy + dy * step
                if not self._area_free(nx, ny, n, ignore_id=id(enemy)):
                    continue
                new_cost = spent + self._enter_cost(nx, ny, n)
                if new_cost > left or new_cost >= cost.get((nx, ny), 10 ** 9):
                    continue
                cost[(nx, ny)] = new_cost
                heapq.heappush(heap, (new_cost, (nx, ny)))
        return covered

    def move_towards(self, enemy, target, max_ft, reach_ft=5, allow=None):
        already = int(getattr(enemy, 'moved_ft', 0) or 0)
        steps = max(0, (int(max_ft) - already) // 5)
        before = self.get_pos(enemy)
        path = self.find_path(enemy, target, steps, reach_ft=reach_ft, allow=allow)
        if path is not None:
            if path:
                nx, ny = path[-1]
                self.place(enemy, nx, ny)
                if before:
                    if self._terrain:
                        moved = self.path_cost(enemy, path)
                    else:
                        moved = max(abs(nx - before[0]), abs(ny - before[1])) * 5
                    enemy.moved_ft = min(max_ft, getattr(enemy, 'moved_ft', 0) + moved)
            return list(path)
        anchor = self._anchor_h(enemy)
        if anchor is None:
            return []
        n = self.span_of(enemy)
        step = 1 if n == 1 else 2
        free = []
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                if dx == 0 and dy == 0:
                    continue
                hx, hy = anchor[0] + dx * step, anchor[1] + dy * step
                if self._area_free(hx, hy, n, ignore_id=id(enemy)):
                    if allow is not None and not allow(hx, hy):
                        continue
                    free.append((hx, hy))
        if self._terrain:
            left = max_ft - int(getattr(enemy, 'moved_ft', 0) or 0)
            free = [cell for cell in free if self._enter_cost(cell[0], cell[1], n) <= left + 1e-9]
        if free:
            hx, hy = _rng().choice(free)
            self.place(enemy, hx / 2, hy / 2)
            if self._terrain:
                spent = self._enter_cost(hx, hy, n)
            else:
                spent = step * 2.5
            enemy.moved_ft = min(max_ft, getattr(enemy, 'moved_ft', 0) + spent)
            return [(hx / 2, hy / 2)]
        return []

    def try_shift_group(self, members, dx, dy, ignore_walls=False, require_path=False):
        """Сдвинуть живые пятна на (dx, dy) клеток, не ломая взаимное расположение.

        Клетка назначения свободна от чужих и, если ignore_walls ложь, от стен.
        require_path не даёт перепрыгнуть стену: у каждого должен быть путь,
        скорость при этом не проверяется. Если хотя бы одному некуда встать,
        карта остаётся как была. Скорость не списывается: это перестановка,
        а не шаг в раунде.
        """
        dx, dy = float(dx), float(dy)
        if abs(dx) < 1e-9 and abs(dy) < 1e-9:
            return False
        group = [enemy for enemy in members if enemy is not None and self.get_pos(enemy)]
        if not group:
            return False
        origins = [(enemy, self.get_pos(enemy)) for enemy in group]
        for enemy, _pos in origins:
            self.unplace(enemy)
        if require_path and not ignore_walls and self.has_terrain():
            blocked = False
            for enemy, pos in origins:
                self.place(enemy, pos[0], pos[1])
                if self.travel_cost(enemy, pos[0] + dx, pos[1] + dy) is None:
                    blocked = True
                self.unplace(enemy)
                if blocked:
                    break
            if blocked:
                for enemy, pos in origins:
                    self.place(enemy, pos[0], pos[1])
                return False
        placed = []
        ok = True
        for enemy, pos in origins:
            nx, ny = pos[0] + dx, pos[1] + dy
            if not self.cell_free(nx, ny, enemy=enemy, ignore_walls=ignore_walls):
                ok = False
                break
            self.place(enemy, nx, ny)
            placed.append(enemy)
        if ok:
            return True
        for enemy in placed:
            self.unplace(enemy)
        for enemy, pos in origins:
            self.place(enemy, pos[0], pos[1])
        return False

    # ---------- сводка для интерфейса ----------
    def describe(self, enemy):
        size = getattr(enemy, 'size', None)
        return f'{size_label(size)} · {size_space(size)}'


# ---------- шаблоны областей 5e ----------
#
# Клетка — 5 футов. Точка начала конуса и линии на сторону света — середина ребра
# пятна, чтобы ось шла по центрам клеток: линия шириной 5 фт занимает один ряд,
# а конус не оставляет дыру в первой клетке. По диагонали точка начала — угол
# пятна (пересечение линий сетки). Клетка входит в область, если шаблон накрывает
# хотя бы половину её площади. Куб и квадрат на плоской карте — блок N×N клеток,
# точка начала в середине ближней грани. Сфера, радиус и цилиндр в плоскости карты
# — круг; высота цилиндра на плоской карте никого не отсекает.

COMPASS = (
    ('восток', 1.0, 0.0),
    ('юго-восток', 1.0, 1.0),
    ('юг', 0.0, 1.0),
    ('юго-запад', -1.0, 1.0),
    ('запад', -1.0, 0.0),
    ('северо-запад', -1.0, -1.0),
    ('север', 0.0, -1.0),
    ('северо-восток', 1.0, -1.0),
)

_SHAPE_ALIASES = {
    'cone': 'cone', 'конус': 'cone',
    'line': 'line', 'линия': 'line',
    'sphere': 'sphere', 'сфера': 'sphere',
    'radius': 'radius', 'радиус': 'radius',
    'cube': 'cube', 'куб': 'cube',
    'square': 'square', 'квадрат': 'square',
    'cylinder': 'cylinder', 'цилиндр': 'cylinder',
}


def canon_shape(shape):
    key = str(shape or '').strip().lower()
    return _SHAPE_ALIASES.get(key, key or 'radius')


def unit_vector(dx, dy):
    length = math.hypot(float(dx), float(dy))
    if length < 1e-9:
        return (1.0, 0.0)
    return (dx / length, dy / length)


def direction_name(dx, dy):
    """Ближнее из восьми направлений. Ось y карты растёт вниз."""
    angle = math.degrees(math.atan2(float(dy), float(dx)))
    index = int(((angle + 22.5) % 360) / 45.0) % 8
    return COMPASS[index][0]


def cardinal_vector(dx, dy):
    """Ближняя сторона света. Нужна кубу: на сетке он не поворачивается."""
    ux, uy = unit_vector(dx, dy)
    if abs(ux) >= abs(uy):
        return (1.0 if ux >= 0 else -1.0, 0.0)
    return (0.0, 1.0 if uy >= 0 else -1.0)


def nearest_intersection(point):
    """Ближний угол клеток к точке в координатах клеток."""
    return (int(math.floor(float(point[0]) + 0.5)),
            int(math.floor(float(point[1]) + 0.5)))


def cube_origin(edge, direction, side_ft):
    """Угол сетки на ближней грани куба так, чтобы блок был по центру края.

    edge — середина ребра или угол, от которого куб уходит в direction.
    """
    count = max(1, int(round(float(side_ft or 5) / 5.0)))
    fx, fy = cardinal_vector(direction[0], direction[1])
    ex, ey = float(edge[0]), float(edge[1])

    def perp(center):
        if count % 2 == 1:
            return int(round(center - 0.5))
        return int(round(center))

    if fx != 0:
        return (int(round(ex)), perp(ey))
    return (perp(ex), int(round(ey)))


def point_distance_ft(battle_map, creature, point):
    """Чебышёв от края пятна до точки, в футах. Точка внутри пятна — 0."""
    pos = battle_map.get_pos(creature) if battle_map is not None else None
    if not pos or point is None:
        return 0.0
    size = float(battle_map.cells_of(creature) or 1)
    ax, ay = float(pos[0]), float(pos[1])
    px, py = float(point[0]), float(point[1])
    if ax <= px <= ax + size:
        dx = 0.0
    else:
        dx = min(abs(px - ax), abs(px - (ax + size)))
    if ay <= py <= ay + size:
        dy = 0.0
    else:
        dy = min(abs(py - ay), abs(py - (ay + size)))
    return max(dx, dy) * 5.0


def footprint_cells(battle_map, creature):
    """Клетки 5 фт, которые занимает существо. Пусто, если его нет на карте."""
    if battle_map is None:
        return frozenset()
    pos = battle_map.get_pos(creature)
    if not pos:
        return frozenset()
    size = float(battle_map.cells_of(creature) or 1)
    ax, ay = float(pos[0]), float(pos[1])
    if size < 1:
        return frozenset([(int(math.floor(ax + 1e-9)), int(math.floor(ay + 1e-9)))])
    count = max(1, int(round(size)))
    x0, y0 = int(math.floor(ax + 1e-9)), int(math.floor(ay + 1e-9))
    return frozenset((x0 + ix, y0 + iy) for ix in range(count) for iy in range(count))


def footprint_center(battle_map, creature):
    pos = battle_map.get_pos(creature) if battle_map is not None else None
    if not pos:
        return None
    size = float(battle_map.cells_of(creature) or 1)
    return (float(pos[0]) + size / 2.0, float(pos[1]) + size / 2.0)


def aim_origin(anchor, size, direction):
    """Точка начала конуса или линии у края пятна в сторону direction."""
    ax, ay = float(anchor[0]), float(anchor[1])
    span = max(0.5, float(size or 1))
    dx, dy = unit_vector(direction[0], direction[1])
    if abs(dx) >= 0.35 and abs(dy) >= 0.35:
        return (ax + span if dx > 0 else ax, ay + span if dy > 0 else ay)
    if abs(dx) > abs(dy):
        return (ax + span if dx > 0 else ax, ay + span / 2.0)
    return (ax + span / 2.0, ay + span if dy > 0 else ay)


def _clip_cell(cell, bounds):
    if bounds is None:
        return True
    width, height = bounds
    cx, cy = cell
    return 0 <= cx < int(width) and 0 <= cy < int(height)


def _sample_covered(cx, cy, predicate, samples=8):
    inside = 0
    total = samples * samples
    step = 1.0 / samples
    for iy in range(samples):
        py = cy + (iy + 0.5) * step
        for ix in range(samples):
            px = cx + (ix + 0.5) * step
            if predicate(px, py):
                inside += 1
    return inside / total >= 0.5 - 1e-9


def _cube_cells(origin, direction, side_ft, bounds):
    count = max(1, int(round(float(side_ft or 5) / 5.0)))
    fx, fy = cardinal_vector(direction[0], direction[1])
    ox, oy = nearest_intersection(origin)
    perp0 = -(count // 2)
    cells = []
    for along in range(count):
        for perp in range(count):
            shift = perp0 + perp
            if fx != 0:
                cx = ox + along if fx > 0 else ox - 1 - along
                cy = oy + shift
            else:
                cy = oy + along if fy > 0 else oy - 1 - along
                cx = ox + shift
            cell = (cx, cy)
            if _clip_cell(cell, bounds):
                cells.append(cell)
    return frozenset(cells)


def _circle_predicate(ox, oy, radius_ft):
    limit = float(radius_ft) + 1e-6

    def predicate(px, py):
        return math.hypot((px - ox) * 5.0, (py - oy) * 5.0) <= limit

    return predicate


def _wedge_predicate(ox, oy, direction, length_ft, half_width_of):
    ux, uy = unit_vector(direction[0], direction[1])
    vx, vy = -uy, ux
    length = float(length_ft) + 1e-6

    def predicate(px, py):
        dx = (px - ox) * 5.0
        dy = (py - oy) * 5.0
        along = dx * ux + dy * uy
        if along <= 1e-6 or along > length:
            return False
        across = abs(dx * vx + dy * vy)
        return across <= half_width_of(along) + 1e-6

    return predicate


def template_cells(shape, origin, direction=None, length_ft=0, width_ft=None, *,
                   bounds=None, height_ft=None):
    """Клетки шаблона. origin — точка в координатах клеток, length_ft — длина,
    радиус или сторона. width_ft задаёт ширину линии (по умолчанию 5).
    height_ft у цилиндра на плоской карте не меняет набор клеток.
    """
    del height_ft
    kind = canon_shape(shape)
    if origin is None:
        return frozenset()
    ox, oy = float(origin[0]), float(origin[1])
    length = max(0.0, float(length_ft or 0))
    if kind in ('cube', 'square'):
        return _cube_cells((ox, oy), direction or (1, 0), length, bounds)
    if kind == 'line':
        width = float(width_ft or 5)
        predicate = _wedge_predicate(
            ox, oy, direction or (1, 0), length, lambda _along: width / 2.0)
        reach = length
    elif kind == 'cone':
        predicate = _wedge_predicate(
            ox, oy, direction or (1, 0), length, lambda along: along / 2.0)
        reach = length
    else:
        predicate = _circle_predicate(ox, oy, length)
        reach = length
    span = int(math.ceil(reach / 5.0)) + 2
    x_min = int(math.floor(ox)) - span
    y_min = int(math.floor(oy)) - span
    cells = []
    for cy in range(y_min, y_min + span * 2 + 3):
        for cx in range(x_min, x_min + span * 2 + 3):
            if not _clip_cell((cx, cy), bounds):
                continue
            if _sample_covered(cx, cy, predicate):
                cells.append((cx, cy))
    return frozenset(cells)


def emanation_cells(battle_map, creature, radius_ft, *, bounds=None):
    """Клетки в пределах radius_ft от края пятна, без клеток самого существа.

    Та же дистанция, что у BattleMap.distance_ft: соседняя клетка — 5 фт.
    """
    if battle_map is None or battle_map.get_pos(creature) is None:
        return frozenset()
    own = footprint_cells(battle_map, creature)
    radius = max(0.0, float(radius_ft or 0))
    pos = battle_map.get_pos(creature)
    size = float(battle_map.cells_of(creature) or 1)
    extra = int(math.ceil(radius / 5.0)) + 2
    x0 = int(math.floor(pos[0])) - extra
    y0 = int(math.floor(pos[1])) - extra
    x1 = int(math.ceil(pos[0] + size)) + extra
    y1 = int(math.ceil(pos[1] + size)) + extra
    anchor = battle_map._anchor_h(creature)
    span = battle_map.span_of(creature)
    cells = []
    for cy in range(y0, y1 + 1):
        for cx in range(x0, x1 + 1):
            cell = (cx, cy)
            if cell in own or not _clip_cell(cell, bounds):
                continue
            gap = BattleMap._gap_h(anchor, span, (cx * 2, cy * 2), 2)
            if BattleMap._distance_from_gap(gap) <= radius + 1e-9:
                cells.append(cell)
    return frozenset(cells)