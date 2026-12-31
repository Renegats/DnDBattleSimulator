"""Оркестратор раунда, независимый от интерфейса.

Ни диалогов, ни виджетов. Возвращает RoundResult: распаковка
`outcome, text = run_round(...)` сохранена, текст собран из CombatEvent
(`result.events`).

Ход внутри раунда — по инициативе 5e (d20 + мод Ловкости), а не сторона за стороной.
"""
import random

from combat_core import (execute_strikes, resolve_strikes, strike_reach,
                         normalize_crit_mode, refresh_legendary_pool,
                         legendary_after_turn, in_range_of, nearest_in_range)
from combat_log import (CombatEvent, InitiativeEntry, InitiativeRoll,
                        RoundResult, format_pos, render_log)


def dex_modifier(enemy) -> int:
    mods = getattr(enemy, 'ability_mods', None) or {}
    if isinstance(mods, dict) and mods.get('dex') is not None:
        try:
            return int(mods['dex'])
        except (TypeError, ValueError):
            pass
    scores = getattr(enemy, 'ability_scores', None) or {}
    raw = scores.get('dex') if isinstance(scores, dict) else None
    if raw is not None:
        try:
            return (int(raw) - 10) // 2
        except (TypeError, ValueError):
            pass
    return 0


def _initiative_bonus(enemy) -> int:
    """Дополнительный бонус к броску, помимо мода Ловкости. По умолчанию 0."""
    raw = getattr(enemy, 'initiative_bonus', 0)
    try:
        return int(raw or 0)
    except (TypeError, ValueError):
        return 0


def initiative_is_locked(enemy) -> bool:
    """Ручное значение, которое переброс не затирает, пока его не сбросят."""
    if not getattr(enemy, 'initiative_locked', False):
        return False
    return getattr(enemy, 'initiative_score', None) is not None


def has_initiative_roll(enemy) -> bool:
    """У существа уже есть итог инициативы этого боя (ручной или брошенный)."""
    return getattr(enemy, 'initiative_score', None) is not None


def reset_initiative(enemies, *, keep_locked=True):
    """Сбрасывает инициативу перед новым боем.

    Зафиксированные ручные значения можно оставить: мастер задал их для сцены.
    Незафиксированные броски прошлого боя снимаются, чтобы следующий бой
    бросил инициативу заново один раз.
    """
    cleared = []
    for enemy in enemies or ():
        if keep_locked and initiative_is_locked(enemy):
            continue
        enemy.initiative_score = None
        enemy.initiative_natural = None
        enemy.initiative_tie = 0
        enemy.initiative_locked = False
        cleared.append(enemy)
    return cleared


def reset_sides_initiative(sides, *, keep_locked=True):
    enemies = [enemy for side in (sides or ()) for enemy in (side or ())]
    return reset_initiative(enemies, keep_locked=keep_locked)


def roll_initiative_value(enemy, rng):
    """d20 + Ловкость + бонус. Пишет итог на существо и снимает фиксацию."""
    natural = int(rng.randint(1, 20))
    modifier = dex_modifier(enemy) + _initiative_bonus(enemy)
    total = natural + modifier
    tie = int(rng.randint(1, 20))
    enemy.initiative_score = int(total)
    enemy.initiative_natural = natural
    enemy.initiative_tie = tie
    enemy.initiative_locked = False
    return total, natural, modifier, tie


def reroll_initiative(enemies, rng=None):
    """Перебрасывает незафиксированных живых. Зафиксированные не трогает.

    rng, если передан, бросает за всех; иначе — rng существа.
    Возвращает (переброшенные, оставленные с фиксацией).
    """
    rolled, kept = [], []
    for enemy in enemies:
        if not getattr(enemy, 'alive', False):
            continue
        if initiative_is_locked(enemy):
            kept.append(enemy)
            continue
        source = rng if rng is not None else (getattr(enemy, '_rng', None) or random)
        roll_initiative_value(enemy, source)
        rolled.append(enemy)
    return rolled, kept


def dex_score(enemy) -> int:
    scores = getattr(enemy, 'ability_scores', None) or {}
    raw = scores.get('dex') if isinstance(scores, dict) else None
    if raw is not None:
        try:
            return int(raw)
        except (TypeError, ValueError):
            pass
    return 10 + 2 * dex_modifier(enemy)


def _kept_initiative_row(enemy):
    total = int(enemy.initiative_score)
    modifier = dex_modifier(enemy) + _initiative_bonus(enemy)
    natural = getattr(enemy, 'initiative_natural', None)
    natural = 0 if natural is None else int(natural)
    tie = int(getattr(enemy, 'initiative_tie', 0) or 0)
    return total, natural, modifier, tie


def living_initiative(sides, rng=None):
    """Живые существа по убыванию инициативы.

    Бросок: d20 + мод Ловкости + дополнительный бонус (по умолчанию 0).
    Уже брошенный или зафиксированный итог не бросается заново и не тратит rng:
    в D&D 5e инициативу кидают один раз в начале боя. Существо без итога
    (новичок в середине боя) получает бросок. Ничья: большее значение Ловкости,
    затем повторный d20. rng, если передан, бросает за всех; иначе — rng существа
    (внедряемый _rng, иначе модульный random).
    """
    rows = []
    for side_idx, side in enumerate(sides):
        for enemy in side:
            if not getattr(enemy, 'alive', False):
                continue
            if has_initiative_roll(enemy):
                total, natural, modifier, tie = _kept_initiative_row(enemy)
            else:
                source = rng
                if source is None:
                    source = getattr(enemy, '_rng', None) or random
                total, natural, modifier, tie = roll_initiative_value(enemy, source)
            rows.append(InitiativeEntry(
                total, dex_score(enemy), tie, side_idx, enemy, natural, modifier))
    rows.sort(key=lambda row: (row[0], row[1], row[2]), reverse=True)
    return rows


def _stamp_reason(events, start, reason):
    if not reason:
        return
    for event in events[start:]:
        if not event.reason:
            event.reason = reason


def _bound_events(pairs, round_no, reason):
    from conditions import describe_removed
    out = []
    for creature, cond in pairs:
        out.append(CombatEvent(
            kind='condition', result='removed', round=round_no,
            condition=cond.get('id'),
            actor=getattr(creature, 'name', None),
            actor_id=id(creature),
            actor_side=getattr(creature, 'side', None),
            reason=reason,
            text=describe_removed(creature, cond, reason)))
    return out


def _from_note(creature, note, round_no):
    auto = bool(note.get('auto_fail'))
    return CombatEvent(
        kind=note.get('kind') or 'save',
        result=note.get('result'),
        text=note.get('text'),
        round=round_no,
        actor=getattr(creature, 'name', None),
        actor_id=id(creature),
        actor_side=getattr(creature, 'side', None),
        natural=note.get('natural'),
        naturals=list(note.get('naturals') or []),
        modifier=note.get('modifier'),
        attack_total=note.get('total'),
        dc=note.get('dc'),
        ac=note.get('dc'),
        save_ability=note.get('save_ability'),
        advantage='auto_fail' if auto else note.get('advantage'),
        resistance_used=bool(note.get('resistance_used')),
        condition=note.get('condition'),
    )


def _open_turn(attacker, sides, round_no):
    from conditions import iter_creatures, release_grapples_from, turn_bounds
    from effects import roll_recharges
    events = _bound_events(turn_bounds(attacker, sides, 'start'), round_no, 'начало хода')
    for creature in iter_creatures(sides):
        for owner, cond in release_grapples_from(creature, sides):
            events.extend(_bound_events([(owner, cond)], round_no, 'источник не может держать'))
    events.extend(roll_recharges(attacker, round_no))
    return events


def _close_turn(attacker, sides, round_no):
    from conditions import tick_rounds_and_saves, turn_bounds
    events = [_from_note(attacker, note, round_no)
              for note in tick_rounds_and_saves(attacker, sides, round_no)]
    events.extend(_bound_events(turn_bounds(attacker, sides, 'end'), round_no, 'конец хода'))
    return events


def _shot_blocked(battle_map, attacker, target):
    """Полное укрытие. На пустой карте всегда ложь."""
    if battle_map is None or not battle_map.has_terrain():
        return False
    if battle_map.get_pos(attacker) is None or battle_map.get_pos(target) is None:
        return False
    return battle_map.combat_cover(attacker, target) == 'total'


def _tracer_of(engine):
    tracer = getattr(engine, 'tracer', None)
    if tracer is None or not getattr(tracer, 'active', False):
        return None
    return tracer


def _note_move(engine, attacker, target, origin, dest, path, battle_map, reason=''):
    tracer = _tracer_of(engine)
    if tracer is None:
        return
    tracer.record_movement(
        attacker, origin, dest, path, battle_map, target=target, reason=reason)


def _move_event(attacker, target, origin, dest, round_no, reason=None):
    return CombatEvent(
        kind='move', round=round_no, actor=attacker.name,
        actor_id=id(attacker), actor_side=getattr(attacker, 'side', None),
        target=getattr(target, 'name', None) if target is not None else None,
        target_id=id(target) if target is not None else None,
        target_side=getattr(target, 'side', None) if target is not None else None,
        action='движение',
        from_pos=(origin[0], origin[1]), to_pos=(dest[0], dest[1]),
        reason=reason,
        text=(f'{attacker.name} перемещается {format_pos(origin)} → '
              f'{format_pos(dest)}'))


def _strike_lands(battle_map, attacker, target, attack):
    """Цель жива, в досягаемости этой атаки и не за полным укрытием."""
    if target is None or not getattr(target, 'alive', False):
        return False
    if battle_map is None:
        return True
    if battle_map.get_pos(attacker) is None or battle_map.get_pos(target) is None:
        return True
    if not in_range_of(attacker, target, attack, battle_map):
        return False
    return not _shot_blocked(battle_map, attacker, target)


def _living_hostiles(attacker, sides, ignore, battle_map):
    found = []
    own = getattr(attacker, 'ignore_sides', None) or set()
    for side_idx, group in enumerate(sides):
        if side_idx == getattr(attacker, 'side', None):
            continue
        if side_idx in ignore or side_idx in own:
            continue
        for enemy in group:
            if not getattr(enemy, 'alive', False):
                continue
            if battle_map is not None and battle_map.get_pos(enemy) is None:
                continue
            found.append(enemy)
    return found


def _pick_chase_target(attacker, attack, sides, ignore, battle_map, budget, allow):
    """Кого догонять оставшейся скоростью, если в досягаемости никого нет."""
    reach = int(getattr(attack, 'range_ft', 5) or 5)
    reachable = [
        enemy for enemy in _living_hostiles(attacker, sides, ignore, battle_map)
        if battle_map.can_close_to(attacker, enemy, budget, reach, allow=allow)
    ]
    if not reachable:
        return None
    strategy = getattr(attacker, 'strategy', None)
    if strategy is not None:
        preferred = strategy.select_target(attacker, sides, ignore)
        if preferred in reachable:
            return preferred
    return min(reachable, key=lambda enemy: (
        battle_map.distance_ft(attacker, enemy), getattr(enemy, 'hp', 0)))


def _ready_target_for_strike(attacker, target, attack, sides, ignore, battle_map,
                             auto_move, budget, allow, round_no, events, reason,
                             engine=None):
    """Цель для очередного удара: текущая, соседняя или после досближения."""
    from battle_strategies import is_healing_attack
    tracer = _tracer_of(engine)
    if is_healing_attack(attack):
        return target
    if _strike_lands(battle_map, attacker, target, attack):
        return target
    alt = nearest_in_range(attacker, attack, ignore, sides, battle_map)
    if _strike_lands(battle_map, attacker, alt, attack):
        if tracer is not None and tracer.full:
            why = 'цель пала' if target is None or not getattr(target, 'alive', False) \
                else 'текущая цель вне досягаемости'
            tracer.record_no_strike(
                f'{why}: ближайшая цель в радиусе — {getattr(alt, "name", "цель")}')
        return alt
    if (not auto_move or battle_map is None
            or battle_map.get_pos(attacker) is None):
        if tracer is not None and tracer.full:
            tracer.record_no_strike('цель вне досягаемости, автоперемещение выключено')
        return None
    remaining = int(budget) - int(getattr(attacker, 'moved_ft', 0) or 0)
    if remaining < 5:
        if tracer is not None and tracer.full:
            tracer.record_no_strike(
                f'не хватает скорости: осталось {remaining} фт, нужно хотя бы 5')
        return None
    chase = _pick_chase_target(
        attacker, attack, sides, ignore, battle_map, budget, allow)
    if chase is None:
        if tracer is not None and tracer.full:
            tracer.record_no_strike(
                'нет цели, до которой можно дойти оставшейся скоростью')
        return None
    origin = battle_map.get_pos(attacker)
    reach = int(getattr(attack, 'range_ft', 5) or 5)
    path = battle_map.move_towards(attacker, chase, budget, reach_ft=reach, allow=allow)
    dest = battle_map.get_pos(attacker)
    if origin and dest and (origin[0], origin[1]) != (dest[0], dest[1]):
        events.append(_move_event(
            attacker, chase, origin, dest, round_no, reason=reason or None))
        _note_move(engine, attacker, chase, origin, dest, path, battle_map,
                   reason=reason or 'досближение между ударами мультиатаки')
    if _strike_lands(battle_map, attacker, chase, attack):
        return chase
    alt = nearest_in_range(attacker, attack, ignore, sides, battle_map)
    if _strike_lands(battle_map, attacker, alt, attack):
        return alt
    if tracer is not None and tracer.full:
        tracer.record_no_strike('после движения цель всё ещё вне досягаемости')
    return None


def _execute_strike_sequence(attacker, target, strikes, sides, ignore_sides,
                             battle_map, auto_move, budget, allow, crit_mode,
                             round_no, events, reason, engine=None):
    """Удары хода. Между атаками мультиатаки тратит оставшуюся скорость.

    Первая атака бьёт уже выбранную цель: подход к ней сделан выше. Если цель
    пала или следующий удар её не достаёт, ищем другую в досягаемости, иначе
    досближаемся оставшимся движением. Легендарные действия сюда не входят.
    """
    ignore = ignore_sides.get(getattr(attacker, 'side', None), set())
    current = target
    struck = False
    tracer = _tracer_of(engine)
    for index, attack in enumerate(strikes):
        if not getattr(attacker, 'alive', False):
            break
        moved_before = int(getattr(attacker, 'moved_ft', 0) or 0)
        note = ''
        if index > 0:
            previous = current
            current = _ready_target_for_strike(
                attacker, current, attack, sides, ignore, battle_map,
                auto_move, budget, allow, round_no, events, reason, engine=engine)
            if current is None:
                break
            moved_now = int(getattr(attacker, 'moved_ft', 0) or 0) - moved_before
            if previous is None or not getattr(previous, 'alive', True):
                note = 'цель пала'
                if moved_now:
                    note = f'{note} → переместился на {moved_now} фт'
                if current is not previous:
                    note = f'{note} → новая цель {getattr(current, "name", "")}'
            elif current is not previous:
                note = f'перенацеливание на {getattr(current, "name", "")}'
                if moved_now:
                    note = f'переместился на {moved_now} фт → {note}'
        elif not _strike_lands(battle_map, attacker, current, attack):
            if tracer is not None and tracer.full:
                tracer.record_no_strike('первая цель вне досягаемости этой атаки')
            break
        start = len(events)
        execute_strikes(
            attacker, current, [attack], sides, ignore_sides, battle_map,
            crit_mode=crit_mode, round_no=round_no, events=events)
        struck = True
        if tracer is not None:
            tracer.record_strike(
                attacker, current, attack, index=index, note=note,
                events=events[start:],
                moved_ft=int(getattr(attacker, 'moved_ft', 0) or 0) - moved_before)
        if current is not None and not getattr(current, 'alive', True):
            current = None
    return struck


def _fear_allow(battle_map, attacker, sides):
    from conditions import fear_sources, movement_blocked_by_fear
    if battle_map is None or not fear_sources(attacker, sides):
        return None

    def allow(hx, hy):
        origin = battle_map._anchor_h(attacker)
        return not movement_blocked_by_fear(
            attacker, origin, (hx, hy), sides, battle_map._anchor_h)

    return allow


def _opening_specials(attacker, sides, ignore, battle_map, focus, round_no):
    from effects import execute_effect, opening_effects, targets_for
    events = []
    for effect in opening_effects(attacker):
        if not targets_for(attacker, effect, sides, ignore, battle_map, focus=focus):
            continue
        events.extend(execute_effect(
            attacker, effect, sides, ignore, battle_map,
            round_no=round_no, focus=focus))
    return events


class ManualAction:
    """Решение игрока вместо мозга. kind: attack, effect, skip, auto."""

    __slots__ = ('kind', 'attack', 'effect', 'target', 'placement', 'include')

    def __init__(self, kind, attack=None, effect=None, target=None,
                 placement=None, include=None):
        self.kind = kind
        self.attack = attack
        self.effect = effect
        self.target = target
        self.placement = placement
        self.include = include


def _manual_note(attacker, text, round_no, target=None):
    return CombatEvent(
        kind='decision', round=round_no, actor=attacker.name, actor_id=id(attacker),
        actor_side=getattr(attacker, 'side', None),
        target=getattr(target, 'name', None) if target is not None else None,
        target_id=id(target) if target is not None else None,
        target_side=getattr(target, 'side', None) if target is not None else None,
        reason='ручное управление', text=text)


def _act_manual(attacker, manual, side_idx, sides, ignore_sides, battle_map,
                auto_move, crit_mode, round_no, events, effective_speed, engine=None):
    """Ход по выбору игрока: одна атака, область или пропуск."""
    ignore = ignore_sides.get(side_idx, set())
    tracer = _tracer_of(engine)
    if tracer is not None:
        tracer.record_manual_action(attacker, manual, battle_map)
    if manual.kind == 'skip':
        events.append(_manual_note(
            attacker, f'🎛 {attacker.name} пропускает ход (ручное управление)', round_no))
        return
    if manual.kind == 'effect':
        effect = manual.effect
        if not effect:
            events.append(_manual_note(
                attacker, f'🎛 {attacker.name}: нет выбранной области', round_no))
            return
        from effects import consume_recharge, execute_effect
        title = effect.get('name') or 'область'
        events.append(_manual_note(
            attacker, f'🎛 {attacker.name}: ручной выбор «{title}»', round_no))
        produced = execute_effect(
            attacker, effect, sides, ignore, battle_map, round_no=round_no,
            placement=manual.placement, include=manual.include)
        if effect.get('recharge') and any(event.result == 'area' for event in produced):
            consume_recharge(attacker, effect.get('name'))
        events.extend(produced)
        return
    target = manual.target
    attack = manual.attack
    if attack is None:
        attacks = list(getattr(attacker, 'attacks', None) or [])
        attack = attacks[0] if attacks else None
    if target is None or attack is None or not getattr(target, 'alive', False):
        events.append(_manual_note(
            attacker, f'{attacker.name} - нет подходящих целей для атаки', round_no))
        return
    events.append(_manual_note(
        attacker,
        f'🎛 {attacker.name}: ручная атака «{getattr(attack, "name", "удар")}» '
        f'по {target.name}',
        round_no, target))
    reach = int(getattr(attack, 'range_ft', 5) or 5)
    budget = effective_speed(attacker)
    allow = _fear_allow(battle_map, attacker, sides)
    if battle_map is not None and battle_map.get_pos(attacker) and battle_map.get_pos(target):
        dist = battle_map.distance_ft(attacker, target)
        blocked = _shot_blocked(battle_map, attacker, target)
        if (dist > reach or blocked) and auto_move and budget - int(
                getattr(attacker, 'moved_ft', 0) or 0) >= 5:
            origin = battle_map.get_pos(attacker)
            path = battle_map.move_towards(attacker, target, budget, reach_ft=reach, allow=allow)
            dest = battle_map.get_pos(attacker)
            if origin and dest and (origin[0], origin[1]) != (dest[0], dest[1]):
                events.append(_move_event(
                    attacker, target, origin, dest, round_no,
                    reason='ручное управление'))
                _note_move(engine, attacker, target, origin, dest, path, battle_map,
                           reason='ручное управление')
            dist = battle_map.distance_ft(attacker, target)
            blocked = _shot_blocked(battle_map, attacker, target)
        if dist > reach:
            events.append(CombatEvent(
                kind='out_of_reach', round=round_no, actor=attacker.name,
                actor_id=id(attacker), actor_side=getattr(attacker, 'side', None),
                target=target.name, target_id=id(target),
                target_side=getattr(target, 'side', None),
                reason='ручное управление',
                text=(f'{attacker.name} не может достать {target.name} '
                      f'({dist} фт > {reach} фт)')))
            return
        if blocked:
            events.append(CombatEvent(
                kind='out_of_reach', result='no_los', round=round_no,
                actor=attacker.name, actor_id=id(attacker),
                actor_side=getattr(attacker, 'side', None),
                target=target.name, target_id=id(target),
                target_side=getattr(target, 'side', None),
                reason='ручное управление',
                text=(f'{attacker.name} не видит {target.name}: полное укрытие')))
            return
    start = len(events)
    execute_strikes(attacker, target, [attack], sides, ignore_sides, battle_map,
                    crit_mode=crit_mode, round_no=round_no, events=events)
    if tracer is not None:
        tracer.record_strike(
            attacker, target, attack, index=0, note='ручная атака',
            events=events[start:])


def _act_turn(attacker, side_idx, sides, side_names, ignore_sides, battle_map,
              engine, auto_move, crit_mode, round_no, events,
              effective_speed, is_incapacitated, try_stand,
              replacing_effect, should_replace_attacks, controller=None):
    """Ход одного существа: состояния, особое действие или удары.

    side_names не используется: сигнатура совпадает с вызовом из раунда,
    чтобы не тащить лишние замыкания.
    """
    del side_names
    tracer = _tracer_of(engine)
    if is_incapacitated(attacker):
        if tracer is not None:
            tracer.mark_incapacitated()
        events.append(CombatEvent(
            kind='condition', result='skip', round=round_no, condition='incapacitated',
            actor=attacker.name, actor_id=id(attacker),
            actor_side=getattr(attacker, 'side', None),
            text=f'{attacker.name} недееспособен и пропускает ход'))
        return
    stood = try_stand(attacker)
    if stood:
        cost, _cond = stood
        events.append(CombatEvent(
            kind='condition', result='removed', round=round_no, condition='prone',
            actor=attacker.name, actor_id=id(attacker),
            actor_side=getattr(attacker, 'side', None),
            text=(f'{attacker.name} встаёт, тратя {cost} фт (половина скорости). '
                  f'Состояние «сбит с ног» снято')))

    manual = controller(attacker, side_idx) if controller is not None else None
    if manual is not None and getattr(manual, 'kind', None) not in (None, 'auto'):
        _act_manual(attacker, manual, side_idx, sides, ignore_sides, battle_map,
                    auto_move, crit_mode, round_no, events, effective_speed,
                    engine=engine)
        return

    ignore = ignore_sides.get(side_idx, set())
    decision = engine.decide(attacker, sides, ignore, battle_map)
    if tracer is not None:
        tracer.record_decision(attacker, decision, sides, ignore, battle_map, engine)
    target = decision.target
    breath = replacing_effect(attacker)
    plan_breath = should_replace_attacks(
        attacker, breath, sides, ignore, battle_map, target)
    if not plan_breath:
        events.extend(_opening_specials(
            attacker, sides, ignore, battle_map, target, round_no))
    if not target:
        fired = _replacing_special(
            attacker, breath if plan_breath else None, sides, ignore,
            battle_map, None, round_no)
        if fired:
            events.extend(fired)
            return
        events.append(CombatEvent(
            kind='no_target', round=round_no, actor=attacker.name,
            actor_id=id(attacker), actor_side=getattr(attacker, 'side', None),
            text=f'{attacker.name} - нет подходящих целей для атаки'))
        return
    if decision.rationale:
        events.append(CombatEvent(
            kind='decision', round=round_no, actor=attacker.name,
            actor_id=id(attacker), actor_side=getattr(attacker, 'side', None),
            target=getattr(target, 'name', None), target_id=id(target),
            target_side=getattr(target, 'side', None),
            reason=decision.rationale,
            action=getattr(decision.attack, 'name', None),
            text=f'🧠 {attacker.name}: {decision.rationale}'))

    if decision.attack is None:     # делегат (tier0/1) или мультиатака
        strikes = resolve_strikes(attacker, target)
        if not strikes:
            events.append(CombatEvent(
                kind='no_attack', round=round_no, actor=attacker.name,
                actor_id=id(attacker), actor_side=getattr(attacker, 'side', None),
                target=getattr(target, 'name', None), target_id=id(target),
                target_side=getattr(target, 'side', None),
                text=f'{attacker.name} - нет доступных атак'))
            return
        reach = strike_reach(strikes)
    else:                           # smart-одиночная (tier>=2)
        strikes = [decision.attack]
        reach = decision.target_dist_ft

    move_reach = reach
    if plan_breath and breath is not None:
        move_reach = max(reach, int(breath.get('range_ft') or 0))
    budget = effective_speed(attacker)
    allow = _fear_allow(battle_map, attacker, sides)
    in_reach = True
    if battle_map is not None and \
            battle_map.get_pos(attacker) and battle_map.get_pos(target):
        dist = battle_map.distance_ft(attacker, target)
        blocked = _shot_blocked(battle_map, attacker, target)
        if decision.move_intent == 'hold' and dist <= move_reach and not blocked:
            pass
        elif (dist > move_reach or blocked) and auto_move and budget - int(
                getattr(attacker, 'moved_ft', 0) or 0) >= 5:
            origin = battle_map.get_pos(attacker)
            path = battle_map.move_towards(attacker, target, budget,
                                           reach_ft=move_reach, allow=allow)
            dest = battle_map.get_pos(attacker)
            if origin and dest and (origin[0], origin[1]) != (dest[0], dest[1]):
                events.append(_move_event(
                    attacker, target, origin, dest, round_no,
                    reason=decision.rationale or None))
                _note_move(engine, attacker, target, origin, dest, path, battle_map,
                           reason=decision.rationale or last_move_reason(decision))
            dist = battle_map.distance_ft(attacker, target)
            blocked = _shot_blocked(battle_map, attacker, target)
        if plan_breath:
            fired = _replacing_special(
                attacker, breath, sides, ignore, battle_map, target, round_no)
            if fired:
                start = len(events)
                events.extend(fired)
                _stamp_reason(events, start, decision.rationale)
                return
        if dist > reach:
            in_reach = False
            events.append(CombatEvent(
                kind='out_of_reach', round=round_no, actor=attacker.name,
                actor_id=id(attacker), actor_side=getattr(attacker, 'side', None),
                target=getattr(target, 'name', None), target_id=id(target),
                target_side=getattr(target, 'side', None),
                reason=decision.rationale or None,
                text=(f'{attacker.name} не может достать {target.name} '
                      f'({dist} фт > {reach} фт)')))
        elif blocked:
            in_reach = False
            events.append(CombatEvent(
                kind='out_of_reach', result='no_los', round=round_no,
                actor=attacker.name, actor_id=id(attacker),
                actor_side=getattr(attacker, 'side', None),
                target=getattr(target, 'name', None), target_id=id(target),
                target_side=getattr(target, 'side', None),
                reason=decision.rationale or None,
                text=(f'{attacker.name} не видит {target.name}: полное укрытие')))
        elif decision.attack is None and decision.tier <= 1 \
                and not getattr(attacker, 'multiattack', None):
            strikes = resolve_strikes(attacker, target)
            if not strikes:
                return
    elif plan_breath:
        fired = _replacing_special(
            attacker, breath, sides, ignore, battle_map, target, round_no)
        if fired:
            start = len(events)
            events.extend(fired)
            _stamp_reason(events, start, decision.rationale)
            return
    if not in_reach:
        return

    before = len(events)
    _execute_strike_sequence(
        attacker, target, strikes, sides, ignore_sides, battle_map,
        auto_move, budget, allow, crit_mode, round_no, events,
        decision.rationale, engine=engine)
    _stamp_reason(events, before, decision.rationale)


def last_move_reason(decision):
    intent = getattr(decision, 'move_intent', None) or ''
    if intent == 'hold':
        return 'держит позицию'
    if intent == 'approach':
        return 'сближение с выбранной целью'
    return intent


def _replacing_special(attacker, effect, sides, ignore, battle_map, focus, round_no):
    from effects import consume_recharge, execute_effect, targets_for
    if effect is None:
        return []
    if not targets_for(attacker, effect, sides, ignore, battle_map, focus=focus):
        return []
    events = execute_effect(
        attacker, effect, sides, ignore, battle_map, round_no=round_no, focus=focus)
    if effect.get('recharge'):
        consume_recharge(attacker, effect.get('name'))
    return events


def run_round(sides, side_names, ignore_sides, battle_map, engine, auto_move=True,
              crit_mode='double_all', rng=None, round_no=None, *, quiet=False,
              controller=None, on_turn=None):
    """Один раунд боя. outcome: 'continue' | 'over' | 'empty'.

    Результат распаковывается в (outcome, text). События — result.events.
    text равен render_log(events). quiet=True не собирает этот текст: пакетный
    прогон считает урон по событиям и не пишет журнал.
    on_turn(attacker) вызывается в начале хода существа. Пакетный Monte Carlo
    колбэк не передаёт.
    """
    if not sides or not any(any(e.alive for e in side) for side in sides):
        return RoundResult('empty', 'Армии не созданы или все мертвы!', [])

    events = [CombatEvent(kind='round_start', round=round_no,
                          text='=== НОВЫЙ РАУНД БОЯ ===')]
    crit_mode = normalize_crit_mode(crit_mode)
    engine.begin_round()

    for side in sides:                      # новый раунд - движение восстановлено
        for e in side:
            e.moved_ft = 0
    if battle_map is not None:              # синхронизация pos с картой
        for side in sides:
            for e in side:
                real = battle_map.get_pos(e)
                if real is not None:
                    e.pos = real

    # Инициатива 5e: один бросок на бой. Повторный вызов living_initiative
    # сохраняет уже выпавшие и ручные значения; новичок без итога бросает.
    order = living_initiative(sides, rng)
    if order:
        shown = ', '.join(f'{enemy.name} ({total})' for total, _dex, _tie, _idx, enemy in order)
        rolls = [InitiativeRoll(
            name=row.enemy.name, side=getattr(row.enemy, 'side', row.side_idx),
            actor_id=id(row.enemy), natural=row.natural, modifier=row.modifier,
            total=row.total, tie_roll=row.tie, dex=row.dex,
        ) for row in order]
        events.append(CombatEvent(
            kind='initiative', round=round_no, text=f'Инициатива: {shown}', rolls=rolls))

    for side in sides:
        for enemy in side:
            refresh_legendary_pool(enemy, reset=False)

    from conditions import effective_speed, is_incapacitated, try_stand
    from effects import replacing_effect, run_lair, should_replace_attacks

    for side in sides:
        for enemy in side:
            if enemy.alive and getattr(enemy, 'lair_actions', None):
                events.extend(run_lair(
                    enemy, sides, ignore_sides, battle_map, round_no))

    previous = None
    tracer = _tracer_of(engine)
    turn_index = 0
    order_count = len(order)
    for order_pos, (_total, _dex, _tie, side_idx, attacker) in enumerate(order, start=1):
        if previous is not None:
            legendary_after_turn(
                previous, sides, ignore_sides, battle_map, crit_mode,
                round_no=round_no, events=events)
        if not attacker.alive:          # умер раньше в этом раунде — ход пропускает
            previous = None
            continue
        refresh_legendary_pool(attacker, reset=True)  # пул возвращается в начале своего хода
        previous = attacker
        turn_index += 1
        events.extend(_open_turn(attacker, sides, round_no))
        if tracer is not None:
            tracer.begin_turn(
                attacker, sides, battle_map, round_no=round_no,
                turn_index=turn_index, initiative_pos=order_pos,
                initiative_total=_total, side_names=side_names, events=events)
            if tracer.full and tracer._current is not None:
                tracer._current['initiative_count'] = order_count
        if on_turn is not None:
            try:
                on_turn(attacker)
            except Exception:
                pass
        try:
            _act_turn(attacker, side_idx, sides, side_names, ignore_sides, battle_map,
                      engine, auto_move, crit_mode, round_no, events,
                      effective_speed, is_incapacitated, try_stand,
                      replacing_effect, should_replace_attacks, controller)
        finally:
            events.extend(_close_turn(attacker, sides, round_no))
            if tracer is not None:
                tracer.end_turn(attacker, events, battle_map)
    if previous is not None:
        legendary_after_turn(
            previous, sides, ignore_sides, battle_map, crit_mode,
            round_no=round_no, events=events)
    events.append(CombatEvent(kind='spacer', round=round_no, text=''))

    for side in sides:                      # фаза регенерации
        for e in side:
            if e.alive and e.regen > 0:
                prev = e.hp
                e.regenerate()
                if e.hp > prev:
                    gained = e.hp - prev
                    events.append(CombatEvent(
                        kind='heal', result='heal', round=round_no, action='регенерация',
                        actor=e.name, actor_id=id(e), actor_side=getattr(e, 'side', None),
                        heal_amount=gained, hp_before=prev, hp_after=e.hp,
                        max_hp=getattr(e, 'max_hp', None),
                        text=(f'💚 {e.name} восстанавливает {gained} HP '
                              f'благодаря регенерации')))

    alive = [side_names[i] for i, s in enumerate(sides) if any(e.alive for e in s)]
    if len(alive) <= 1:
        if alive:
            events.append(CombatEvent(
                kind='round_end', result='victory', round=round_no,
                text=f'\n🎉 {alive[0]} ПОБЕДИЛА!\n'))
            outcome = 'over'
        else:
            events.append(CombatEvent(
                kind='round_end', result='draw', round=round_no,
                text='\n⚔️ Все стороны уничтожены! Ничья.\n'))
            outcome = 'over'
    else:
        events.append(CombatEvent(
            kind='round_end', result='continue', round=round_no,
            text=f"\nБитва продолжается: {' vs '.join(alive)}\n"))
        outcome = 'continue'
    text = '' if quiet else render_log(events)
    return RoundResult(outcome, text, events)