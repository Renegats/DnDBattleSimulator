"""Слой принятия решений существа (v1 + объяснимость).

Единый источник истины о семантике урона: dmg_canon + условия иммунитета.
Иммунитет «дробящий от немагического оружия» УСЛОВНЫЙ: магическая атака его
пробивает (RAW: Magic Weapons / сопротивление немагическому оружию).
"""
import re
from typing import List

from conditions import (HARD_DISABLE, attack_modifiers, charm_blocks,
                        effective_speed, fear_sources, has_condition,
                        is_incapacitated)
from terrain import COVER_RANK, COVER_TOTAL

DMG_CANON_TRIGGERS = [
    ('bludgeoning', ['дроб', 'bludgeon']),
    ('piercing',    ['колю', 'пронз', 'pierc']),
    ('slashing',    ['руб', 'slash']),
    ('acid',        ['кисл', 'acid']),
    ('fire',        ['огон', 'огн', 'fire']),
    ('cold',        ['хол', 'cold']),
    ('lightning',   ['электр', 'молн', 'lightn']),
    ('thunder',     ['гром', 'thund']),
    ('poison',      ['яд', 'poison']),
    ('necrotic',    ['некрот', 'necrot']),
    ('radiant',     ['излуч', 'сия', 'radiant']),
    ('psychic',     ['псих', 'psychic']),
    ('force',       ['силов', 'force']),
]

TIER_NAMES = {0: 'Рефлекторный', 1: 'Инстинктивный', 2: 'Тактический',
              3: 'Оптимизирующий', 4: 'Стратегический'}

NONMAGICAL_MARKERS = ('немагическ', 'не магическ', 'nonmagical', 'non-magical')


def dmg_canon(s) -> str:
    if not s:
        return ''
    low = str(s).lower()
    for canon, triggs in DMG_CANON_TRIGGERS:
        if any(t in low for t in triggs):
            return canon
    return low.strip()


def is_nonmagical_only(entry) -> bool:
    """Запись защиты ограничена немагическим источником?"""
    low = str(entry).lower()
    return any(m in low for m in NONMAGICAL_MARKERS)


def immunity_blocks(entry, magical: bool) -> bool:
    """Блокирует ли запись защиты урон от атаки с флагом magical.
    Условная запись («от немагического оружия») магическую атаку НЕ блокирует."""
    return not (magical and is_nonmagical_only(entry))


def active_defenses(entries, magical: bool) -> set:
    """Множество канонических типов, реально действующих против этой атаки."""
    return {dmg_canon(x) for x in (entries or []) if immunity_blocks(x, magical)}


_DIE_AVG = {'d4': 2.5, 'd6': 3.5, 'd8': 4.5, 'd10': 5.5, 'd12': 6.5, 'd20': 10.5}


def _avg_dice(dtype: str) -> float:
    m = re.search(r'd(\d+)', str(dtype or ''))
    if not m:
        return 0.0
    return _DIE_AVG.get('d' + m.group(1), (int(m.group(1)) + 1) / 2.0)


def tier_from_int(int_score) -> int:
    if int_score is None:
        return 2
    try:
        v = int(int_score)
    except (TypeError, ValueError):
        return 2
    if v <= 3:
        return 0
    if v <= 7:
        return 1
    if v <= 11:
        return 2
    if v <= 15:
        return 3
    return 4


class Decision:
    __slots__ = ('target', 'attack', 'move_intent', 'target_dist_ft', 'tier', 'rationale')

    def __init__(self, target, attack, move_intent, target_dist_ft, tier, rationale=''):
        self.target = target
        self.attack = attack
        self.move_intent = move_intent
        self.target_dist_ft = target_dist_ft
        self.tier = tier
        self.rationale = rationale


class DecisionEngine:
    """Stateless-мозг + журнал объяснимости (self._round_log)."""

    def __init__(self):
        self._round_log: List[dict] = []
        self.explain = True
        self.tracer = None

    def begin_round(self):
        self._round_log = []

    def get_round_log(self):
        return list(self._round_log)

    def _log(self, **kw):
        if self.explain:
            self._round_log.append(kw)

    # ---------- главный вход ----------
    def decide(self, attacker, sides, ignore, battle_map=None):
        from battle_strategies import distance_ft_between

        int_score = (attacker.ability_scores or {}).get('int')
        tier = tier_from_int(int_score)
        arch = attacker.strategy.__class__.__name__
        target = attacker.strategy.select_target(attacker, sides, ignore)

        if is_incapacitated(attacker):
            rationale = 'недееспособен: ход пропущен'
            self._log(unit=attacker.name, side=attacker.side, int_score=int_score,
                      tier=tier, tier_name=TIER_NAMES[tier], archetype=arch,
                      target_name=None, target_reason=rationale,
                      attack_name=None, attack_reason='', candidates=[],
                      move_intent='hold', move_reason='', multiattack=False,
                      rationale=rationale)
            return Decision(None, None, 'hold', 0, tier, rationale)

        if target is None:
            self._log(unit=attacker.name, side=attacker.side, int_score=int_score,
                      tier=tier, tier_name=TIER_NAMES[tier], archetype=arch,
                      target_name=None, target_reason='нет живых целей',
                      attack_name=None, attack_reason='', candidates=[],
                      move_intent='approach', move_reason='', multiattack=False,
                      rationale='')
            return Decision(None, None, 'approach', 5, tier, '')

        target, condition_note = self._condition_target(
            attacker, target, sides, ignore, tier)
        if target is not None and battle_map is not None and battle_map.has_terrain():
            target, terrain_note = self._terrain_target(
                attacker, target, sides, ignore, battle_map)
            if terrain_note:
                condition_note = (f'{condition_note}; {terrain_note}'
                                  if condition_note else terrain_note)
        if target is None:
            self._log(unit=attacker.name, side=attacker.side, int_score=int_score,
                      tier=tier, tier_name=TIER_NAMES[tier], archetype=arch,
                      target_name=None, target_reason=condition_note,
                      attack_name=None, attack_reason='', candidates=[],
                      move_intent='hold', move_reason=condition_note,
                      multiattack=False, rationale=condition_note)
            return Decision(None, None, 'hold', 5, tier, condition_note)

        target_reason = f'архетип {arch} выбрал цель'
        if condition_note:
            target_reason = f'{target_reason}; {condition_note}'
        if tier >= 2 and self._all_immune(attacker, target):
            alt = self._first_not_fully_immune(
                attacker, sides, ignore, skip=target, battle_map=battle_map)
            if alt is not None:
                target_reason = (f'архетип {arch} выбрал {target.name}, но весь арсенал '
                                 f'иммунен -> A5 переключил на {alt.name}')
                target = alt
            else:
                target_reason = (f'архетип {arch} выбрал {target.name}; A5: альтернатив '
                                 f'не найдено, бьём иммунного (выбора нет)')

        if getattr(attacker, 'multiattack', None):
            strikes_desc = ' + '.join(f"{s['attack']}×{s.get('count', 1)}"
                                      for s in attacker.multiattack)
            self._log(unit=attacker.name, side=attacker.side, int_score=int_score,
                      tier=tier, tier_name=TIER_NAMES[tier], archetype=arch,
                      target_name=target.name, target_reason=target_reason,
                      attack_name=None, attack_reason=f'мультиатака: {strikes_desc}',
                      candidates=[], move_intent=self._move_intent(attacker), move_reason='',
                      multiattack=True, rationale=condition_note or '')
            return Decision(target, None, self._move_intent(attacker), 5, tier,
                            condition_note or '')

        if tier == 0:
            self._log(unit=attacker.name, side=attacker.side, int_score=int_score,
                      tier=tier, tier_name=TIER_NAMES[tier], archetype=arch,
                      target_name=target.name, target_reason=target_reason,
                      attack_name=None,
                      attack_reason=f'Tier 0: решение полностью у архетипа {arch}, '
                                    f'мозг не вмешивается',
                      candidates=[], move_intent=self._move_intent(attacker), move_reason='',
                      multiattack=False, rationale=condition_note or '')
            return Decision(target, None, self._move_intent(attacker), 5, tier,
                            condition_note or '')

        dist_now = distance_ft_between(attacker, target)
        attack, reason, candidates = self._pick_attack(
            attacker, target, tier, dist_now, battle_map)

        if attack is None:
            self._log(unit=attacker.name, side=attacker.side, int_score=int_score,
                      tier=tier, tier_name=TIER_NAMES[tier], archetype=arch,
                      target_name=target.name, target_reason=target_reason,
                      attack_name=None, attack_reason=reason or 'нет доступных атак',
                      candidates=candidates, move_intent='approach', move_reason='',
                      multiattack=False, rationale=reason)
            return Decision(target, None, 'approach', 5, tier, reason)

        reach = getattr(attack, 'range_ft', 5)
        move_intent = 'approach'
        move_reason = f'подойти на {reach} фт (дистанция {dist_now:.0f})'

        if reach > 5 and dist_now <= reach and self._should_hold(attacker, target, dist_now):
            move_intent = 'hold'
            why = []
            if attacker.max_hp and attacker.hp / attacker.max_hp < 0.5:
                why.append(f'ранен ({attacker.hp}/{attacker.max_hp})')
            if any(getattr(a, 'range_ft', 5) <= 5 for a in getattr(target, 'attacks', [])):
                why.append('враг опасен в melee')
            move_reason = (f'держит дистанцию: {attack.name} достаёт с {dist_now:.0f} фт '
                           f'(reach {reach}), и ' + ' + '.join(why))
            reason = (reason + '; ' if reason else '') + 'держит дистанцию (стреляет издалека)'

        if effective_speed(attacker) <= 0:
            move_intent = 'hold'
            note = 'скорость 0, без сближения'
            reason = (reason + '; ' if reason else '') + note
        if condition_note:
            reason = (reason + '; ' if reason else '') + condition_note

        self._log(unit=attacker.name, side=attacker.side, int_score=int_score,
                  tier=tier, tier_name=TIER_NAMES[tier], archetype=arch,
                  target_name=target.name, target_reason=target_reason,
                  attack_name=attack.name, attack_reason=reason,
                  candidates=candidates, move_intent=move_intent,
                  move_reason=move_reason, multiattack=False, rationale=reason)
        return Decision(target, attack, move_intent, reach, tier, reason)

    def _move_intent(self, attacker, default='approach'):
        if effective_speed(attacker) <= 0:
            return 'hold'
        return default

    def _enemies(self, attacker, sides, ignore):
        found = []
        own = getattr(attacker, 'ignore_sides', None) or set()
        for side_idx, group in enumerate(sides):
            if side_idx == getattr(attacker, 'side', None) or side_idx in ignore or side_idx in own:
                continue
            for enemy in group:
                if getattr(enemy, 'alive', False) and not charm_blocks(attacker, enemy):
                    found.append(enemy)
        return found

    def _reach(self, attacker):
        attacks = getattr(attacker, 'attacks', None) or []
        if not attacks:
            return 5
        return max(getattr(attack, 'range_ft', 5) for attack in attacks)

    def _rider_disable(self, attacker):
        found = set()
        for attack in getattr(attacker, 'attacks', None) or []:
            for rider in getattr(attack, 'riders', None) or []:
                if isinstance(rider, dict) and rider.get('condition') in HARD_DISABLE:
                    found.add(rider['condition'])
        return found

    def _condition_target(self, attacker, target, sides, ignore, tier):
        """Очарование, скорость 0, страх, преимущество и уже наложенный контроль."""
        from battle_strategies import distance_ft_between
        notes = []
        enemies = self._enemies(attacker, sides, ignore)
        if charm_blocks(attacker, target):
            notes.append('очарован и не атакует источник')
            target = enemies[0] if enemies else None
            if target is None:
                return None, 'очарован и не может атаковать источник'
        if target is None:
            return None, '; '.join(notes)

        reach = self._reach(attacker)
        if effective_speed(attacker) <= 0:
            notes.append('скорость 0: только цель в досягаемости')

            def in_reach(enemy):
                return distance_ft_between(attacker, enemy) <= reach

            if not in_reach(target):
                near = [enemy for enemy in enemies if in_reach(enemy)]
                target = near[0] if near else None
                if target is None:
                    return None, 'скорость 0: нет цели в досягаемости'

        feared = {id(source) for source in fear_sources(attacker, sides)}
        if feared and target is not None:
            def must_close(enemy):
                return (id(enemy) in feared
                        and distance_ft_between(attacker, enemy) > reach)

            if must_close(target):
                alt = [enemy for enemy in enemies if not must_close(enemy)]
                if alt:
                    notes.append('испуган: не сближается с источником')
                    target = alt[0]
                else:
                    return None, 'испуган: не может приблизиться к источнику'

        if tier >= 2 and target is not None:
            disables = self._rider_disable(attacker)
            if disables and all(has_condition(target, cid) for cid in disables):
                alt = [enemy for enemy in enemies
                       if not all(has_condition(enemy, cid) for cid in disables)]
                if alt:
                    notes.append('не тратит контроль на уже выведенную цель')
                    target = min(alt, key=lambda enemy: distance_ft_between(attacker, enemy))

            def grants(enemy):
                adv, dis, _force = attack_modifiers(
                    attacker, enemy, distance_ft_between(attacker, enemy))
                return adv and not dis

            if target is not None and not grants(target):
                better = [enemy for enemy in enemies if grants(enemy)]
                if better:
                    notes.append('предпочитает цель, по которой есть преимущество')
                    target = min(better, key=lambda enemy: (
                        distance_ft_between(attacker, enemy), getattr(enemy, 'hp', 0)))
        return target, '; '.join(notes)

    # ---------- A5 ----------
    def _all_immune(self, attacker, target) -> bool:
        raw = list(getattr(target, 'immunities', []) or [])
        if not raw:
            return False
        for a in attacker.attacks:
            imm = active_defenses(raw, bool(getattr(a, 'magical', False)))
            if dmg_canon(getattr(a, 'damage_type', '')) not in imm:
                return False
        return True

    def _first_not_fully_immune(self, attacker, sides, ignore, skip, battle_map=None):
        for side_idx, side_enemies in enumerate(sides):
            if side_idx == attacker.side or side_idx in ignore \
                    or side_idx in getattr(attacker, 'ignore_sides', set()):
                continue
            for e in side_enemies:
                if not (e.alive and e is not skip and not self._all_immune(attacker, e)):
                    continue
                if (battle_map is not None and battle_map.has_terrain()
                        and not self._shot_possible(attacker, e, battle_map)):
                    continue
                return e
        return None

    # ---------- B1/B2/B3 ----------
    def _terrain_target(self, attacker, target, sides, ignore, battle_map):
        """Не бьёт в полное укрытие, если есть кого видеть. Меньшее укрытие лучше."""
        enemies = [enemy for enemy in self._enemies(attacker, sides, ignore)
                   if self._shot_possible(attacker, enemy, battle_map)]
        if not enemies:
            return None, 'нет цели с линией обзора'
        note = ''
        if target not in enemies:
            target = min(enemies, key=lambda enemy: battle_map.distance_ft(attacker, enemy))
            note = 'цель за полным укрытием, выбрана доступная'
        reach = self._reach(attacker)

        def rank(enemy):
            return COVER_RANK.get(battle_map.combat_cover(attacker, enemy), 0)

        visible = [enemy for enemy in enemies
                   if battle_map.combat_cover(attacker, enemy) != COVER_TOTAL
                   and battle_map.distance_ft(attacker, enemy) <= reach]
        if visible and target not in visible:
            target = min(visible, key=lambda enemy: (
                rank(enemy), battle_map.distance_ft(attacker, enemy),
                getattr(enemy, 'hp', 0)))
            extra = 'бьёт видимую цель'
            note = f'{note}; {extra}' if note else extra
        elif visible and rank(target) > 0:
            better = [enemy for enemy in visible if rank(enemy) < rank(target)]
            if better:
                target = min(better, key=lambda enemy: (rank(enemy), getattr(enemy, 'hp', 0)))
                extra = 'предпочитает цель с меньшим укрытием'
                note = f'{note}; {extra}' if note else extra
        return target, note

    def _shot_possible(self, attacker, enemy, battle_map):
        if battle_map.get_pos(attacker) is None or battle_map.get_pos(enemy) is None:
            return True
        reach = self._reach(attacker)
        if (battle_map.combat_cover(attacker, enemy) != COVER_TOTAL
                and battle_map.distance_ft(attacker, enemy) <= reach):
            return True
        speed = effective_speed(attacker)
        if battle_map.can_reach_shot(attacker, enemy, speed, reach):
            return True
        return battle_map.can_reach_shot(attacker, enemy, max(int(speed or 0), 1000), reach)

    def _pick_attack(self, attacker, target, tier, dist_now, battle_map=None):
        use_defense = tier >= 2
        use_hit = tier >= 3
        raw_imm = list(getattr(target, 'immunities', []) or [])
        raw_res = list(getattr(target, 'resistances', []) or [])
        ac = getattr(target, 'ac', 10)
        if battle_map is not None and battle_map.has_terrain():
            bonus, _cover = battle_map.cover_bonus(attacker, target)
            if bonus:
                ac += bonus

        def metrics(a):
            magical = bool(getattr(a, 'magical', False))
            c = dmg_canon(getattr(a, 'damage_type', ''))
            eff = 1.0
            if use_defense:
                imm = active_defenses(raw_imm, magical)
                res = active_defenses(raw_res, magical)
                eff = 0.0 if c in imm else (0.5 if c in res else 1.0)
            avg = a.damage_dice_count * _avg_dice(a.damage_dice_type) + a.damage_modifier
            extra_avg = 0.0
            for extra in getattr(a, 'extra_damage', None) or []:
                part = (extra.get('dice_count', 0) * _avg_dice(extra.get('dice_type', 'd6'))
                        + extra.get('modifier', 0))
                if use_defense:
                    extra_type = dmg_canon(extra.get('damage_type', ''))
                    part_eff = 0.0 if extra_type in imm else (0.5 if extra_type in res else 1.0)
                    part *= part_eff
                extra_avg += part
            adv, dis, _force = attack_modifiers(attacker, target, dist_now)
            factor = 1.25 if adv and not dis else (0.75 if dis and not adv else 1.0)
            ev = avg * eff + extra_avg
            if use_hit:
                p_hit = max(0.05, min(0.95, (21 - max(1, ac - a.attack_bonus)) / 20.0))
                ev *= p_hit
            return ev * factor, eff

        from battle_strategies import is_healing_attack
        ally = getattr(target, 'side', None) == getattr(attacker, 'side', None)
        catalog = list(attacker.attacks)
        if ally:
            catalog = [a for a in catalog if is_healing_attack(a)]
        else:
            catalog = [a for a in catalog if not is_healing_attack(a)]

        reachable = [a for a in catalog if getattr(a, 'range_ft', 5) >= dist_now]
        pool, prefer_far = (reachable, False) if reachable else (list(catalog), True)

        best, best_ev, best_eff, best_reach = None, -1.0, -1.0, None
        candidates = []
        for a in catalog:
            r = getattr(a, 'range_ft', 5)
            magical = bool(getattr(a, 'magical', False))
            ev, eff = metrics(a)
            in_pool = a in pool
            if not in_pool:
                rej = f'не достаёт с {dist_now:.0f} фт (reach {r}) [B1]'
            elif eff == 0.0 and use_defense:
                rej = 'цель иммунна к этому типу [B2]'
            else:
                rej = ''
            if in_pool:
                if best is None:
                    better = True
                else:
                    pri_new, pri_old = (1 if eff > 0 else 0), (1 if best_eff > 0 else 0)
                    if pri_new != pri_old:
                        better = pri_new > pri_old
                    elif abs(ev - best_ev) > 1e-9:
                        better = ev > best_ev
                    else:
                        better = (r < best_reach) if not prefer_far else (r > best_reach)
                if better:
                    best, best_ev, best_eff, best_reach = a, ev, eff, r
            dtype_txt = (getattr(a, 'damage_type', '') or '—') + (' ✦' if magical else '')
            candidates.append({'name': a.name, 'reach': r, 'dmg_type': dtype_txt,
                               'eff': round(eff, 2), 'ev': round(ev, 1),
                               'magical': magical, 'reject': rej})

        if best is not None:
            for cd in candidates:
                if cd['name'] == best.name:
                    cd['chosen'] = True
                    cd['reject'] = ''

        reason = ''
        if best is not None:
            if use_defense and best_eff == 0.0:
                reason = f'весь арсенал иммунен цели ({getattr(best, "damage_type", "")})'
            elif use_defense and 0 < best_eff < 1.0:
                reason = f'цель сопротивляется {getattr(best, "damage_type", "")} (урон пополам) [B2]'
            elif getattr(best, 'magical', False) and any(is_nonmagical_only(x) for x in raw_imm):
                reason = 'магическое оружие пробивает иммунитет к немагическому [B2✦]'
            elif use_hit:
                reason = 'макс. EV с учётом шанса попадания [B3]'
        return best, reason, candidates

    # ---------- hold ----------
    def _should_hold(self, attacker, target, dist_now) -> bool:
        if attacker.max_hp and attacker.hp / attacker.max_hp < 0.5:
            return True
        for a in getattr(target, 'attacks', []):
            if getattr(a, 'range_ft', 5) <= 5:
                return True
        return False