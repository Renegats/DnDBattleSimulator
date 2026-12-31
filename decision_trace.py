"""Трассировка решений ИИ и сводка боя. Без привязки к интерфейсу.

Полный след пишется только для одиночного боя: снимок поля в начале хода,
кандидаты, выбранный вариант, путь и удары мультиатаки. Monte Carlo держит
только счётчики — без снимков и без разбора каждого варианта.

Оценки в следе повторяют фактические правила кода. Если выбор цели — правило
архетипа («самый слабый из доступных»), в причине так и записано, без
выдуманной формулы.
"""
from __future__ import annotations

import copy
from typing import Any

from battle_history import ensure_uid
from battle_strategies import (AggressiveStrategy, DefensiveStrategy,
                               RandomStrategy, SupportStrategy, damage_score,
                               distance_ft_between, is_healing_attack)
from conditions import attack_modifiers, charm_blocks, effective_speed
from decision_engine import _avg_dice, dmg_canon

TRACE_OFF = 'off'
TRACE_FULL = 'full'
TRACE_AGGREGATE = 'aggregate'

_STRATEGY_RULE = {
    'AggressiveStrategy': 'агрессивная: самый слабый (меньше HP) из доступных',
    'DefensiveStrategy': 'защитная: самый опасный (больший бонус атаки) из доступных',
    'RandomStrategy': 'случайная: случайная цель из доступных',
    'SupportStrategy': 'поддержка: раненый союзник, иначе самый слабый враг',
}


def empty_aggregates():
    return {
        'attacks': 0,
        'hits': 0,
        'misses': 0,
        'misses_by_side': {},
        'attacks_by_side': {},
        'overkill': 0,
        'unreachable': 0,
        'no_attack_turns': 0,
        'movement_limited': 0,
        'damage_by_round': {},
        'damage_by_round_side': {},
        'damage_by_round_creature': {},
        'turns': 0,
        'manual_turns': 0,
    }


def _plain(value):
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if isinstance(value, (str, bool)) or value is None:
        return value
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        return float(value)
    return str(value)


def _pos_pair(pos):
    if not pos or not isinstance(pos, (list, tuple)) or len(pos) < 2:
        return None
    return [pos[0], pos[1]]


def _uid(creature):
    if creature is None:
        return None
    return ensure_uid(creature)


def _name(creature):
    if creature is None:
        return None
    return getattr(creature, 'name', None)


def _side_key(side):
    if side is None:
        return None
    return str(int(side))


def hit_chance(attacker, target, attack, dist_now, battle_map=None):
    """Шанс попадания по той же формуле, что B3 в decision_engine."""
    if attack is None or target is None:
        return None
    ac = getattr(target, 'ac', 10) or 10
    if battle_map is not None and getattr(battle_map, 'has_terrain', lambda: False)():
        try:
            bonus, _cover = battle_map.cover_bonus(attacker, target)
        except Exception:
            bonus = 0
        if bonus:
            ac += bonus
    bonus = getattr(attack, 'attack_bonus', 0) or 0
    p_hit = max(0.05, min(0.95, (21 - max(1, ac - bonus)) / 20.0))
    adv, dis, _force = attack_modifiers(attacker, target, dist_now)
    if adv and not dis:
        p_hit = min(0.95, p_hit * 1.25)
    elif dis and not adv:
        p_hit = max(0.05, p_hit * 0.75)
    return round(p_hit, 3)


def expected_damage(attack, target=None, *, use_defense=True):
    if attack is None:
        return 0.0
    avg = (getattr(attack, 'damage_dice_count', 0) or 0) * _avg_dice(
        getattr(attack, 'damage_dice_type', 'd6'))
    avg += getattr(attack, 'damage_modifier', 0) or 0
    extra = 0.0
    for part in getattr(attack, 'extra_damage', None) or []:
        extra += ((part.get('dice_count', 0) or 0) * _avg_dice(part.get('dice_type', 'd6'))
                  + (part.get('modifier', 0) or 0))
    total = avg + extra
    if use_defense and target is not None:
        raw_imm = {dmg_canon(x) for x in (getattr(target, 'immunities', None) or [])}
        raw_res = {dmg_canon(x) for x in (getattr(target, 'resistances', None) or [])}
        canon = dmg_canon(getattr(attack, 'damage_type', ''))
        if canon in raw_imm:
            total = 0.0
        elif canon in raw_res:
            total *= 0.5
    return round(float(total), 2)


def kill_chance(p_hit, exp_dmg, target):
    if p_hit is None or target is None:
        return None
    hp = getattr(target, 'hp', 0) or 0
    if hp <= 0:
        return 0.0
    if exp_dmg <= 0:
        return 0.0
    if exp_dmg >= hp:
        return round(float(p_hit), 3)
    return round(float(p_hit) * min(1.0, exp_dmg / float(hp)), 3)


def _reach_of(attacker, attack=None):
    if attack is not None:
        return int(getattr(attack, 'range_ft', 5) or 5)
    attacks = getattr(attacker, 'attacks', None) or []
    if getattr(attacker, 'multiattack', None):
        by_name = {a.name: getattr(a, 'range_ft', 5) for a in attacks}
        ranges = [by_name[s['attack']] for s in attacker.multiattack if s.get('attack') in by_name]
        if ranges:
            return int(min(ranges) or 5)
    if not attacks:
        return 5
    return int(max(getattr(a, 'range_ft', 5) or 5 for a in attacks))


def _distance(attacker, target, battle_map):
    if (battle_map is not None and battle_map.get_pos(attacker) is not None
            and battle_map.get_pos(target) is not None):
        return float(battle_map.distance_ft(attacker, target))
    return float(distance_ft_between(attacker, target))


def _move_cost_ft(attacker, target, battle_map, reach):
    dist = _distance(attacker, target, battle_map)
    if dist <= reach:
        return 0
    if battle_map is not None and battle_map.get_pos(attacker) is not None:
        try:
            cost = battle_map.travel_cost(attacker, *(battle_map.get_pos(target) or (0, 0)))
        except Exception:
            cost = None
        if cost is not None:
            # travel_cost — путь до клетки цели; для удара достаточно подойти на reach.
            need = max(0.0, dist - reach)
            return int(round(min(float(cost), need if need else float(cost))))
    return int(max(0, round(dist - reach)))


def snapshot_battlefield(sides, battle_map, side_names=None):
    """Позиции и хиты всех существ. Годится для повторного показа хода."""
    creatures = []
    for side_index, side in enumerate(sides or []):
        side_name = None
        if side_names and side_index < len(side_names):
            side_name = str(side_names[side_index])
        for enemy in side or []:
            pos = None
            if battle_map is not None:
                pos = battle_map.get_pos(enemy)
            if pos is None:
                pos = getattr(enemy, 'pos', None)
            creatures.append({
                'uid': _uid(enemy),
                'name': getattr(enemy, 'name', ''),
                'side': int(getattr(enemy, 'side', side_index) or 0),
                'side_name': side_name,
                'hp': int(getattr(enemy, 'hp', 0) or 0),
                'max_hp': int(getattr(enemy, 'max_hp', 0) or 0),
                'alive': bool(getattr(enemy, 'alive', False)),
                'ac': int(getattr(enemy, 'ac', 10) or 10),
                'speed': int(getattr(enemy, 'speed', 0) or 0),
                'moved_ft': int(getattr(enemy, 'moved_ft', 0) or 0),
                'size': getattr(enemy, 'size', None) or 'Средний',
                'pos': _pos_pair(pos),
            })
    terrain = []
    width = height = 0
    if battle_map is not None:
        width = int(battle_map.width)
        height = int(battle_map.height)
        if hasattr(battle_map, 'terrain_records'):
            terrain = battle_map.terrain_records()
    return {
        'width': width,
        'height': height,
        'terrain': terrain,
        'creatures': creatures,
        'side_names': [str(name) for name in (side_names or [])],
    }


def _living_hostiles(attacker, sides, ignore):
    found = []
    own = getattr(attacker, 'ignore_sides', None) or set()
    ignore = ignore or set()
    for side_idx, group in enumerate(sides or []):
        if side_idx == getattr(attacker, 'side', None):
            continue
        if side_idx in ignore or side_idx in own:
            continue
        for enemy in group or []:
            found.append(enemy)
    return found


def _support_allies(attacker, sides, ignore):
    if not any(is_healing_attack(a) for a in getattr(attacker, 'attacks', None) or []):
        return []
    found = []
    ignore = ignore or set()
    for side_idx, group in enumerate(sides or []):
        if side_idx != getattr(attacker, 'side', None) or side_idx in ignore:
            continue
        for ally in group or []:
            if ally is attacker:
                continue
            if getattr(ally, 'alive', False) and getattr(ally, 'hp', 0) < getattr(ally, 'max_hp', 1) * 0.7:
                found.append(ally)
    return found


def _strategy_rule(attacker):
    strategy = getattr(attacker, 'strategy', None)
    name = strategy.__class__.__name__ if strategy is not None else ''
    return name, _STRATEGY_RULE.get(name, f'архетип {name or "не задан"} выбирает цель')


def _tier_pools(attacker, candidates, battle_map):
    reach = _reach_of(attacker)
    speed = int(getattr(attacker, 'speed', 30) or 0)
    def dist(enemy):
        return _distance(attacker, enemy, battle_map)
    living = [enemy for enemy in candidates if getattr(enemy, 'alive', False)]
    tier1 = [enemy for enemy in living if dist(enemy) <= reach]
    tier2 = [enemy for enemy in living if reach < dist(enemy) <= reach + speed]
    far = [enemy for enemy in living if dist(enemy) > reach + speed]
    return reach, speed, living, tier1, tier2, far


def _prefer_score(attacker, enemy):
    strategy = getattr(attacker, 'strategy', None)
    if isinstance(strategy, AggressiveStrategy) or isinstance(strategy, SupportStrategy):
        return float(getattr(enemy, 'hp', 0) or 0), 'hp'
    if isinstance(strategy, DefensiveStrategy):
        bonus = max((getattr(a, 'attack_bonus', 0) or 0
                     for a in getattr(enemy, 'attacks', None) or []), default=0)
        return float(bonus), 'attack_bonus'
    if isinstance(strategy, RandomStrategy):
        return 0.0, 'random'
    return float(getattr(enemy, 'hp', 0) or 0), 'hp'


def explain_target_candidates(attacker, sides, ignore, chosen, battle_map=None,
                              engine_reason=''):
    """Кандидаты-цели и честные причины отказа по правилам архетипа и мозга."""
    arch, rule = _strategy_rule(attacker)
    hostiles = _living_hostiles(attacker, sides, ignore)
    allies = _support_allies(attacker, sides, ignore) if isinstance(
        getattr(attacker, 'strategy', None), SupportStrategy) else []
    if allies:
        hostiles = list(allies) + list(hostiles)
        rule = 'поддержка: сначала раненый союзник из доступных, иначе враг'
    reach, speed, living, tier1, tier2, far = _tier_pools(attacker, hostiles, battle_map)
    remaining = max(0, int(effective_speed(attacker)) - int(getattr(attacker, 'moved_ft', 0) or 0))
    pool = tier1 or tier2 or living
    pool_ids = {id(enemy) for enemy in pool}
    rows = []
    for enemy in hostiles:
        dist = _distance(attacker, enemy, battle_map)
        alive = bool(getattr(enemy, 'alive', False))
        cost = _move_cost_ft(attacker, enemy, battle_map, reach)
        score, score_kind = _prefer_score(attacker, enemy)
        reject = ''
        if not alive:
            reject = 'цель мертва'
        elif charm_blocks(attacker, enemy):
            reject = 'очарован: нельзя атаковать источник'
        elif id(enemy) not in pool_ids and pool:
            if tier1 and dist > reach:
                reject = (f'вне досягаемости ({dist:.0f} фт > {reach} фт); '
                          f'архетип сначала бьёт тех, кто уже в радиусе')
            elif tier2 and dist > reach + speed:
                reject = (f'дальше скорости ({dist:.0f} фт > {reach}+{speed} фт); '
                          f'есть цели, до которых можно дойти')
            else:
                reject = 'не входит в пул доступных целей архетипа'
        elif cost > remaining and dist > reach:
            reject = f'не хватает скорости: нужно {cost} фт, осталось {remaining} фт'
        chosen_flag = chosen is enemy
        if chosen_flag:
            reject = ''
        attack = None
        attacks = [a for a in (getattr(attacker, 'attacks', None) or [])
                   if not is_healing_attack(a)]
        if attacks:
            attack = attacks[0]
        p_hit = hit_chance(attacker, enemy, attack, dist, battle_map) if alive else None
        exp = expected_damage(attack, enemy) if attack is not None else 0.0
        rows.append({
            'kind': 'target',
            'option': getattr(attack, 'name', None) or 'цель',
            'target': getattr(enemy, 'name', ''),
            'target_uid': _uid(enemy),
            'target_side': getattr(enemy, 'side', None),
            'alive': alive,
            'hp': int(getattr(enemy, 'hp', 0) or 0),
            'distance_ft': round(dist, 1),
            'to_hit': p_hit,
            'expected_damage': exp,
            'kill_chance': kill_chance(p_hit, exp, enemy) if alive else 0.0,
            'move_ft': cost,
            'score': score,
            'score_kind': score_kind,
            'chosen': chosen_flag,
            'reject': reject,
            'pos': _pos_pair(
                battle_map.get_pos(enemy) if battle_map is not None
                else getattr(enemy, 'pos', None)),
        })
    chosen_reason = rule
    if engine_reason:
        chosen_reason = f'{rule}; {engine_reason}'
    if chosen is None:
        chosen_reason = engine_reason or 'нет подходящих целей'
    return {
        'archetype': arch,
        'rule': rule,
        'reach_ft': reach,
        'speed_ft': speed,
        'remaining_ft': remaining,
        'reason': chosen_reason,
        'candidates': rows,
    }


def explain_attack_candidates(attacker, target, engine_candidates, chosen_attack,
                              battle_map=None, attack_reason=''):
    """Варианты оружия: берём кандидатов мозга, если они есть, иначе список атак."""
    dist = _distance(attacker, target, battle_map) if target is not None else 0.0
    rows = []
    if engine_candidates:
        for item in engine_candidates:
            name = item.get('name')
            attack = next((a for a in (attacker.attacks or []) if a.name == name), None)
            p_hit = hit_chance(attacker, target, attack, dist, battle_map) if attack else None
            exp = item.get('ev')
            if exp is None and attack is not None:
                exp = expected_damage(attack, target)
            reject = item.get('reject') or ''
            chosen_flag = bool(item.get('chosen')) or (
                chosen_attack is not None and name == getattr(chosen_attack, 'name', None))
            if chosen_flag:
                reject = ''
            elif not reject and chosen_attack is not None:
                reject = 'ниже ожидаемый урон или хуже досягаемость'
            rows.append({
                'kind': 'attack',
                'option': name,
                'target': _name(target),
                'target_uid': _uid(target),
                'to_hit': p_hit,
                'expected_damage': exp,
                'kill_chance': kill_chance(p_hit, exp or 0.0, target),
                'move_ft': 0 if (attack is not None and dist <= getattr(attack, 'range_ft', 5))
                else _move_cost_ft(attacker, target, battle_map,
                                   getattr(attack, 'range_ft', 5) if attack else 5),
                'score': item.get('ev'),
                'reach_ft': item.get('reach'),
                'chosen': chosen_flag,
                'reject': reject,
                'reason': attack_reason if chosen_flag else reject,
            })
        return rows

    catalog = list(getattr(attacker, 'attacks', None) or [])
    if getattr(attacker, 'multiattack', None):
        by_name = {a.name: a for a in catalog}
        seen = []
        for spec in attacker.multiattack:
            attack = by_name.get(spec.get('attack'))
            if attack is None or attack in seen:
                continue
            seen.append(attack)
            count = int(spec.get('count', 1) or 1)
            p_hit = hit_chance(attacker, target, attack, dist, battle_map)
            exp = expected_damage(attack, target)
            rows.append({
                'kind': 'attack',
                'option': f"{attack.name}×{count}",
                'target': _name(target),
                'target_uid': _uid(target),
                'to_hit': p_hit,
                'expected_damage': exp,
                'kill_chance': kill_chance(p_hit, exp, target),
                'move_ft': 0 if dist <= getattr(attack, 'range_ft', 5)
                else _move_cost_ft(attacker, target, battle_map, getattr(attack, 'range_ft', 5)),
                'score': exp,
                'reach_ft': getattr(attack, 'range_ft', 5),
                'chosen': True,
                'reject': '',
                'reason': 'мультиатака: удары заданы статблоком, мозг атаку не выбирает',
            })
        return rows

    strategy = getattr(attacker, 'strategy', None)
    picked = chosen_attack
    for attack in catalog:
        if is_healing_attack(attack) and target is not None \
                and getattr(target, 'side', None) != getattr(attacker, 'side', None):
            continue
        reach = getattr(attack, 'range_ft', 5)
        p_hit = hit_chance(attacker, target, attack, dist, battle_map)
        exp = expected_damage(attack, target)
        chosen_flag = picked is attack or (
            picked is not None and getattr(picked, 'name', None) == attack.name)
        reject = ''
        if not chosen_flag:
            if dist > reach and any(dist <= getattr(a, 'range_ft', 5) for a in catalog):
                reject = f'не достаёт с {dist:.0f} фт (reach {reach})'
            elif isinstance(strategy, AggressiveStrategy):
                reject = 'агрессивная тактика берёт атаку с большим средним уроном'
            elif isinstance(strategy, DefensiveStrategy):
                reject = 'защитная тактика берёт атаку с большим бонусом попадания'
            elif isinstance(strategy, RandomStrategy):
                reject = 'случайная тактика выбрала другую атаку'
            else:
                reject = attack_reason or 'не выбрана архетипом'
        score = damage_score(attack) if not isinstance(strategy, DefensiveStrategy) \
            else float(getattr(attack, 'attack_bonus', 0) or 0)
        rows.append({
            'kind': 'attack',
            'option': attack.name,
            'target': _name(target),
            'target_uid': _uid(target),
            'to_hit': p_hit,
            'expected_damage': exp,
            'kill_chance': kill_chance(p_hit, exp, target),
            'move_ft': 0 if dist <= reach else _move_cost_ft(
                attacker, target, battle_map, reach),
            'score': round(float(score), 2),
            'reach_ft': reach,
            'chosen': chosen_flag,
            'reject': reject,
            'reason': attack_reason if chosen_flag else reject,
        })
    return rows


def _event_damage(event):
    total = 0
    for part in getattr(event, 'damages', None) or []:
        try:
            total += int(getattr(part, 'final', 0) or 0)
        except (TypeError, ValueError):
            continue
    return total


def apply_event_to_aggregates(agg, event):
    if event is None:
        return
    kind = getattr(event, 'kind', None)
    result = getattr(event, 'result', None)
    side = _side_key(getattr(event, 'actor_side', None))
    round_no = getattr(event, 'round', None)
    if kind == 'attack':
        agg['attacks'] += 1
        if side is not None:
            agg['attacks_by_side'][side] = agg['attacks_by_side'].get(side, 0) + 1
        if result in ('miss', 'nat1'):
            agg['misses'] += 1
            if side is not None:
                agg['misses_by_side'][side] = agg['misses_by_side'].get(side, 0) + 1
        elif result in ('hit', 'crit'):
            agg['hits'] += 1
        dmg = _event_damage(event)
        hp_before = getattr(event, 'hp_before', None)
        hp_after = getattr(event, 'hp_after', None)
        if dmg and hp_before is not None and hp_after == 0 and dmg > int(hp_before):
            agg['overkill'] += int(dmg) - int(hp_before)
        if dmg and round_no is not None:
            key = str(int(round_no))
            agg['damage_by_round'][key] = agg['damage_by_round'].get(key, 0) + dmg
            if side is not None:
                bucket = agg['damage_by_round_side'].setdefault(side, {})
                bucket[key] = bucket.get(key, 0) + dmg
            actor = getattr(event, 'actor', None)
            if actor:
                bucket = agg['damage_by_round_creature'].setdefault(str(actor), {})
                bucket[key] = bucket.get(key, 0) + dmg
    elif kind == 'out_of_reach':
        agg['unreachable'] += 1
        agg['movement_limited'] += 1
    elif kind == 'no_target':
        agg['unreachable'] += 1
    elif kind == 'no_attack':
        agg['no_attack_turns'] += 1


def summarize_events(events, *, winner=None, outcome=None):
    agg = empty_aggregates()
    actors_attacked = set()
    actors_seen = set()
    for event in events or []:
        apply_event_to_aggregates(agg, event)
        if getattr(event, 'kind', None) in ('attack', 'heal') and event.actor:
            actors_attacked.add((event.round, event.actor_id or event.actor))
        if getattr(event, 'kind', None) == 'initiative':
            continue
        if event.actor and event.round and event.kind not in (
                'round_start', 'round_end', 'spacer', 'initiative'):
            actors_seen.add((event.round, event.actor_id or event.actor))
    no_attack = 0
    for key in actors_seen:
        if key not in actors_attacked:
            no_attack += 1
    if no_attack:
        agg['no_attack_turns'] = max(agg['no_attack_turns'], no_attack)
    miss_rate = {}
    for side, total in agg['attacks_by_side'].items():
        miss_rate[side] = (agg['misses_by_side'].get(side, 0) / total) if total else 0.0
    agg['miss_rate_by_side'] = miss_rate
    agg['winner'] = winner
    agg['outcome'] = outcome
    return agg


def merge_aggregates(parts):
    out = empty_aggregates()
    n = 0
    damage_round_sum = {}
    damage_side_sum = {}
    damage_creature_sum = {}
    miss_rate_acc = {}
    miss_rate_n = {}
    winners = {}
    for part in parts or []:
        if not part:
            continue
        n += 1
        for key in ('attacks', 'hits', 'misses', 'overkill', 'unreachable',
                    'no_attack_turns', 'movement_limited', 'turns', 'manual_turns'):
            out[key] += int(part.get(key) or 0)
        for side, value in (part.get('attacks_by_side') or {}).items():
            out['attacks_by_side'][side] = out['attacks_by_side'].get(side, 0) + int(value)
        for side, value in (part.get('misses_by_side') or {}).items():
            out['misses_by_side'][side] = out['misses_by_side'].get(side, 0) + int(value)
        for rnd, value in (part.get('damage_by_round') or {}).items():
            damage_round_sum[rnd] = damage_round_sum.get(rnd, 0) + int(value)
        for side, bucket in (part.get('damage_by_round_side') or {}).items():
            dest = damage_side_sum.setdefault(side, {})
            for rnd, value in bucket.items():
                dest[rnd] = dest.get(rnd, 0) + int(value)
        for name, bucket in (part.get('damage_by_round_creature') or {}).items():
            dest = damage_creature_sum.setdefault(name, {})
            for rnd, value in bucket.items():
                dest[rnd] = dest.get(rnd, 0) + int(value)
        for side, rate in (part.get('miss_rate_by_side') or {}).items():
            miss_rate_acc[side] = miss_rate_acc.get(side, 0.0) + float(rate)
            miss_rate_n[side] = miss_rate_n.get(side, 0) + 1
        winner = part.get('winner')
        if winner:
            winners[winner] = winners.get(winner, 0) + 1
    if n:
        out['damage_by_round'] = {key: value / n for key, value in damage_round_sum.items()}
        out['damage_by_round_side'] = {
            side: {rnd: val / n for rnd, val in bucket.items()}
            for side, bucket in damage_side_sum.items()
        }
        out['damage_by_round_creature'] = {
            name: {rnd: val / n for rnd, val in bucket.items()}
            for name, bucket in damage_creature_sum.items()
        }
        out['overkill'] = out['overkill'] / n
        out['unreachable'] = out['unreachable'] / n
        out['no_attack_turns'] = out['no_attack_turns'] / n
        out['movement_limited'] = out['movement_limited'] / n
        out['battles'] = n
        out['win_counts'] = winners
        rates = {}
        for side, total in out['attacks_by_side'].items():
            rates[side] = (out['misses_by_side'].get(side, 0) / total) if total else 0.0
        out['miss_rate_by_side'] = rates
    else:
        out['battles'] = 0
        out['win_counts'] = {}
        out['miss_rate_by_side'] = {}
    return out


class BattleTracer:
    """Сборщик следа. mode: full | aggregate | off."""

    def __init__(self, mode=TRACE_FULL):
        self.mode = mode if mode in (TRACE_OFF, TRACE_FULL, TRACE_AGGREGATE) else TRACE_FULL
        self.turns = []
        self.aggregates = empty_aggregates()
        self._current = None
        self._turn_events_start = 0
        self.side_names = []

    @property
    def full(self):
        return self.mode == TRACE_FULL

    @property
    def active(self):
        return self.mode != TRACE_OFF

    def reset(self):
        self.turns = []
        self.aggregates = empty_aggregates()
        self._current = None
        self._turn_events_start = 0

    def dump(self):
        return {
            'mode': self.mode,
            'turns': _plain(self.turns),
            'aggregates': _plain(self.aggregates),
            'side_names': list(self.side_names),
        }

    def load(self, payload):
        data = payload or {}
        self.mode = data.get('mode') or self.mode
        self.turns = _plain(data.get('turns') or [])
        self.aggregates = data.get('aggregates') or empty_aggregates()
        self.side_names = list(data.get('side_names') or [])
        self._current = None

    def begin_turn(self, attacker, sides, battle_map, *, round_no, turn_index,
                   initiative_pos, initiative_total, side_names=None, events=None):
        if not self.active:
            return
        self.side_names = list(side_names or self.side_names)
        self.aggregates['turns'] += 1
        self._turn_events_start = len(events or [])
        if not self.full:
            self._current = {
                'actor': _name(attacker),
                'actor_uid': _uid(attacker),
                'manual': False,
                'attacked': False,
            }
            return
        speed = int(effective_speed(attacker) or 0)
        moved = int(getattr(attacker, 'moved_ft', 0) or 0)
        self._current = {
            'round': int(round_no or 0),
            'turn_index': int(turn_index),
            'initiative_pos': int(initiative_pos),
            'initiative_total': initiative_total,
            'initiative_count': None,
            'actor': _name(attacker),
            'actor_uid': _uid(attacker),
            'actor_side': getattr(attacker, 'side', None),
            'manual': False,
            'incapacitated': False,
            'snapshot': snapshot_battlefield(sides, battle_map, side_names),
            'speed_ft': speed,
            'moved_ft_start': moved,
            'remaining_ft_start': max(0, speed - moved),
            'decision': {},
            'candidates': [],
            'target_candidates': [],
            'chosen': {},
            'rejected': [],
            'movement': {
                'path': [],
                'used_ft': 0,
                'remaining_ft': max(0, speed - moved),
                'budget_ft': speed,
                'label': f'{moved}/{speed} фт',
            },
            'strikes': [],
            'events': [],
            'attacked': False,
        }

    def mark_manual(self):
        if self._current is not None:
            self._current['manual'] = True
            self.aggregates['manual_turns'] += 1

    def mark_incapacitated(self, reason='недееспособен: ход пропущен'):
        if not self.full or self._current is None:
            return
        self._current['incapacitated'] = True
        self._current['chosen'] = {
            'action': None,
            'target': None,
            'reason': reason,
        }

    def record_decision(self, attacker, decision, sides, ignore, battle_map, engine):
        if not self.full or self._current is None or self._current.get('manual'):
            return
        log = []
        if engine is not None and hasattr(engine, 'get_round_log'):
            log = engine.get_round_log()
        last = log[-1] if log else {}
        target = getattr(decision, 'target', None)
        attack = getattr(decision, 'attack', None)
        target_info = explain_target_candidates(
            attacker, sides, ignore, target, battle_map,
            engine_reason=last.get('target_reason') or getattr(decision, 'rationale', '') or '')
        attack_rows = explain_attack_candidates(
            attacker, target, last.get('candidates') or [], attack, battle_map,
            attack_reason=last.get('attack_reason') or '')
        rejected = []
        for row in target_info['candidates']:
            if not row.get('chosen'):
                rejected.append({
                    'option': row.get('target'),
                    'reason': row.get('reject') or 'не выбрана архетипом',
                })
        for row in attack_rows:
            if not row.get('chosen'):
                rejected.append({
                    'option': row.get('option'),
                    'reason': row.get('reject') or 'не выбрана',
                })
        self._current['decision'] = {
            'tier': getattr(decision, 'tier', None),
            'move_intent': getattr(decision, 'move_intent', None),
            'rationale': getattr(decision, 'rationale', '') or last.get('rationale') or '',
            'target_reason': target_info['reason'],
            'attack_reason': last.get('attack_reason') or '',
            'move_reason': last.get('move_reason') or '',
            'archetype': target_info['archetype'],
            'rule': target_info['rule'],
            'multiattack': bool(getattr(attacker, 'multiattack', None)),
        }
        self._current['target_candidates'] = target_info['candidates']
        self._current['candidates'] = attack_rows + [
            row for row in target_info['candidates']
        ]
        self._current['chosen'] = {
            'action': getattr(attack, 'name', None) or (
                'мультиатака' if getattr(attacker, 'multiattack', None) else None),
            'target': _name(target),
            'target_uid': _uid(target),
            'reason': target_info['reason'],
            'attack_reason': last.get('attack_reason') or getattr(decision, 'rationale', ''),
            'move_intent': getattr(decision, 'move_intent', None),
        }
        self._current['rejected'] = rejected
        reach = _reach_of(attacker, attack)
        self._current['reach_ft'] = reach

    def record_manual_action(self, attacker, manual, battle_map):
        if self._current is None:
            return
        self.mark_manual()
        if not self.full:
            return
        target = getattr(manual, 'target', None)
        attack = getattr(manual, 'attack', None)
        kind = getattr(manual, 'kind', None)
        reason = 'ручное управление: решение принял игрок, разбора ИИ нет'
        action = kind
        if kind == 'attack':
            action = getattr(attack, 'name', None) or 'атака'
        elif kind == 'effect':
            effect = getattr(manual, 'effect', None) or {}
            action = effect.get('name') or 'область'
        elif kind == 'skip':
            action = 'пропуск хода'
        self._current['chosen'] = {
            'action': action,
            'target': _name(target),
            'target_uid': _uid(target),
            'reason': reason,
            'attack_reason': '',
            'move_intent': None,
        }
        self._current['decision'] = {
            'manual': True,
            'rationale': reason,
            'target_reason': reason,
            'attack_reason': '',
            'move_reason': '',
        }
        self._current['candidates'] = []
        self._current['target_candidates'] = []
        self._current['rejected'] = []
        if attack is not None:
            self._current['reach_ft'] = int(getattr(attack, 'range_ft', 5) or 5)
        else:
            self._current['reach_ft'] = _reach_of(attacker)

    def record_movement(self, attacker, origin, dest, path, battle_map, *,
                        target=None, reason=''):
        if self._current is None:
            return
        speed = int(self._current.get('speed_ft') or effective_speed(attacker) or 0)
        used = int(getattr(attacker, 'moved_ft', 0) or 0)
        remaining = max(0, speed - used)
        points = []
        if origin:
            points.append(_pos_pair(origin))
        for point in path or []:
            pair = _pos_pair(point)
            if pair and pair not in points:
                points.append(pair)
        if dest and _pos_pair(dest) not in points:
            points.append(_pos_pair(dest))
        step = {
            'from': _pos_pair(origin),
            'to': _pos_pair(dest),
            'path': points,
            'used_ft': used,
            'remaining_ft': remaining,
            'budget_ft': speed,
            'label': f'{used}/{speed} фт',
            'target': _name(target),
            'reason': reason or '',
        }
        if not self.full:
            return
        movement = self._current.setdefault('movement', {})
        history = movement.setdefault('steps', [])
        history.append(step)
        movement.update({
            'path': points,
            'used_ft': used,
            'remaining_ft': remaining,
            'budget_ft': speed,
            'label': f'{used}/{speed} фт',
            'from': history[0]['from'] if history else _pos_pair(origin),
            'to': _pos_pair(dest),
        })

    def record_strike(self, attacker, target, attack, *, index, note='',
                      events=None, moved_ft=0):
        if self._current is None:
            return
        if events:
            attacked = any(getattr(event, 'kind', None) in ('attack', 'heal')
                           for event in events)
            if attacked:
                self._current['attacked'] = True
        if not self.full:
            return
        died = target is not None and not getattr(target, 'alive', True)
        strike = {
            'index': int(index) + 1,
            'attack': getattr(attack, 'name', None),
            'target': _name(target),
            'target_uid': _uid(target),
            'target_died': bool(died),
            'moved_ft': int(moved_ft or 0),
            'note': note or '',
            'events': [],
        }
        for event in events or []:
            strike['events'].append({
                'kind': getattr(event, 'kind', None),
                'result': getattr(event, 'result', None),
                'text': getattr(event, 'text', None),
                'target': getattr(event, 'target', None),
            })
            if getattr(event, 'kind', None) == 'death':
                strike['target_died'] = True
        self._current.setdefault('strikes', []).append(strike)

    def record_no_strike(self, reason):
        if not self.full or self._current is None:
            return
        self._current.setdefault('strikes', []).append({
            'index': len(self._current.get('strikes') or []) + 1,
            'attack': None,
            'target': None,
            'target_died': False,
            'moved_ft': 0,
            'note': reason,
            'events': [],
        })

    def end_turn(self, attacker, events, battle_map):
        if not self.active:
            return
        slice_events = list(events or [])[self._turn_events_start:]
        attacked = any(getattr(event, 'kind', None) in ('attack', 'heal')
                       and (getattr(event, 'actor_id', None) == id(attacker)
                            or getattr(event, 'actor', None) == getattr(attacker, 'name', None))
                       for event in slice_events)
        if self._current is not None:
            self._current['attacked'] = bool(self._current.get('attacked') or attacked)
        if not attacked:
            self.aggregates['no_attack_turns'] += 1
        for event in slice_events:
            apply_event_to_aggregates(self.aggregates, event)
        if self.full and self._current is not None:
            speed = int(self._current.get('speed_ft') or 0)
            used = int(getattr(attacker, 'moved_ft', 0) or 0)
            movement = self._current.setdefault('movement', {})
            movement['used_ft'] = used
            movement['remaining_ft'] = max(0, speed - used)
            movement['budget_ft'] = speed
            movement['label'] = f'{used}/{speed} фт'
            self._current['events'] = [
                {
                    'kind': getattr(event, 'kind', None),
                    'text': getattr(event, 'text', None),
                    'actor': getattr(event, 'actor', None),
                    'target': getattr(event, 'target', None),
                    'round': getattr(event, 'round', None),
                }
                for event in slice_events if getattr(event, 'text', None)
            ]
            self._current['snapshot_end'] = None
            self.turns.append(self._current)
        self._current = None

    def finish_battle(self, events=None, *, winner=None, outcome=None):
        if events and self.mode == TRACE_AGGREGATE and not self.aggregates.get('attacks'):
            self.aggregates = summarize_events(events, winner=winner, outcome=outcome)
        else:
            summary = summarize_events(events or [], winner=winner, outcome=outcome)
            # Счётчики хода уже собраны; добираем победителя и доли промахов.
            self.aggregates['winner'] = winner
            self.aggregates['outcome'] = outcome
            rates = {}
            for side, total in (self.aggregates.get('attacks_by_side') or {}).items():
                rates[side] = (
                    self.aggregates['misses_by_side'].get(side, 0) / total) if total else 0.0
            self.aggregates['miss_rate_by_side'] = rates
            if not self.aggregates.get('damage_by_round') and summary.get('damage_by_round'):
                self.aggregates['damage_by_round'] = summary['damage_by_round']
        return self.aggregates

    def turn_for_event(self, event):
        """Индекс хода для строки журнала: раунд + актёр."""
        if event is None or not self.turns:
            return 0
        round_no = getattr(event, 'round', None)
        actor = getattr(event, 'actor', None)
        actor_id = getattr(event, 'actor_id', None)
        best = 0
        for index, turn in enumerate(self.turns):
            if round_no is not None and turn.get('round') != round_no:
                continue
            if actor and turn.get('actor') == actor:
                return index
            if actor_id is not None and turn.get('actor_uid') and actor == turn.get('actor'):
                return index
            if round_no is not None and turn.get('round') == round_no:
                best = index
        if round_no is None:
            return max(0, len(self.turns) - 1)
        return best

    def snapshot_at(self, index):
        if not self.turns:
            return None
        index = max(0, min(int(index), len(self.turns) - 1))
        return copy.deepcopy(self.turns[index].get('snapshot'))
