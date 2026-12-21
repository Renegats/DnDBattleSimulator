"""Перевод снимка LSS в модель существа симулятора и русские строки журнала."""
from __future__ import annotations

import re

from conditions import CATALOG, apply_condition, clear_conditions, set_exhaustion
from entities import Attack, Enemy

ABILITY_KEYS = ('str', 'dex', 'con', 'int', 'wis', 'cha')
ABILITY_RU = {
    'str': 'Сила', 'dex': 'Ловкость', 'con': 'Телосложение',
    'int': 'Интеллект', 'wis': 'Мудрость', 'cha': 'Харизма',
}
SAVE_RU = {
    'str': 'Сил', 'dex': 'Лов', 'con': 'Тел',
    'int': 'Инт', 'wis': 'Мдр', 'cha': 'Хар',
}

_CONDITION_ALIASES = {}
for _cid, _name, _short, _color, _hidden in CATALOG:
    _CONDITION_ALIASES[_cid] = _cid
    _CONDITION_ALIASES[_name.casefold()] = _cid
    _CONDITION_ALIASES[_short.casefold()] = _cid

_CONDITION_ALIASES.update({
    'ослеплен': 'blinded', 'ослеплён': 'blinded',
    'очарован': 'charmed',
    'оглохший': 'deafened', 'глухота': 'deafened',
    'испуган': 'frightened',
    'схвачен': 'grappled',
    'недееспособен': 'incapacitated',
    'невидимый': 'invisible',
    'парализован': 'paralyzed',
    'окаменевший': 'petrified',
    'отравлен': 'poisoned',
    'сбит с ног': 'prone', 'лежит': 'prone', 'ничком': 'prone',
    'опутан': 'restrained',
    'ошеломлен': 'stunned', 'ошеломлён': 'stunned',
    'без сознания': 'unconscious',
    'истощение': 'exhaustion', 'истощён': 'exhaustion',
})

_DAMAGE_RE = re.compile(
    r'^\s*(\d+)\s*[dд]\s*(\d+)\s*([+-]\s*\d+)?\s*$', re.IGNORECASE)
_FLAT_RE = re.compile(r'^\s*([+-]?\d+)\s*$')
_BONUS_RE = re.compile(r'([+-]?\d+)')


def parse_attack_bonus(value) -> int:
    if isinstance(value, (int, float)):
        return int(value)
    match = _BONUS_RE.search(str(value or ''))
    return int(match.group(1)) if match else 0


def parse_damage_formula(text):
    """'1d8+3' -> (1, 'd8', 3). Пустое и неизвестное дают запасную 1d4."""
    raw = str(text or '').strip().replace(' ', '')
    if not raw:
        return 1, 'd4', 0
    match = _DAMAGE_RE.match(raw)
    if match:
        modifier = int(match.group(3).replace(' ', '')) if match.group(3) else 0
        return int(match.group(1)), f'd{int(match.group(2))}', modifier
    flat = _FLAT_RE.match(raw)
    if flat:
        return 0, 'd4', int(flat.group(1))
    return 1, 'd4', 0


def condition_id_of(value) -> str | None:
    text = str(value or '').strip()
    if not text:
        return None
    return _CONDITION_ALIASES.get(text) or _CONDITION_ALIASES.get(text.casefold())


def freshness_label(freshness) -> str:
    return {
        'current': 'актуален',
        'stale': 'устарел',
        'missing': 'лист ещё не открыт',
    }.get(str(freshness or ''), str(freshness or 'нет снимка'))


def _as_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _attacks_from_snapshot(snapshot) -> list:
    catalog = (snapshot or {}).get('catalog') or {}
    rows = catalog.get('attacks')
    if not rows:
        rows = (snapshot or {}).get('attacks') or []
    attacks = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        name = str(item.get('name') or 'Атака')
        bonus = parse_attack_bonus(item.get('attackBonus'))
        count, dice, modifier = parse_damage_formula(item.get('damage'))
        if count <= 0:
            count, dice = 1, 'd4'
            # плоский урон кладём в модификатор, кость оставляем минимальной
        attacks.append(Attack(
            name, bonus, max(1, count) if count else 1, dice, modifier,
            str(item.get('damageType') or ''), 5, False))
    if not attacks:
        attacks.append(Attack('Атака', 0, 1, 'd4', 0, '', 5, False))
    return attacks


def _spells_from_snapshot(snapshot) -> list:
    catalog = (snapshot or {}).get('catalog') or {}
    spells = catalog.get('spells')
    if spells is None:
        spells = (snapshot or {}).get('preparedSpells') or []
    result = []
    for item in spells or []:
        if isinstance(item, dict):
            name = item.get('name') or item.get('id') or 'Заклинание'
            level = item.get('level')
            desc = f'Уровень {level}' if level is not None else ''
            result.append({'name': str(name), 'desc': desc})
        elif item:
            result.append({'name': str(item), 'desc': ''})
    return result


def snapshot_fields(character_state, roster_member=None) -> dict:
    """Поля для Enemy. freshness=missing / snapshot=null не роняют разбор."""
    state = character_state or {}
    roster_member = roster_member or {}
    snapshot = state.get('snapshot')
    freshness = state.get('freshness') or ('missing' if snapshot is None else 'current')
    character_id = state.get('characterId') or roster_member.get('characterId')
    name = (snapshot or {}).get('name') or roster_member.get('name') or 'Персонаж LSS'
    color = roster_member.get('color') or (snapshot or {}).get('color')
    fields = {
        'character_id': character_id,
        'name': name,
        'freshness': freshness,
        'missing': snapshot is None or freshness == 'missing',
        'color': color,
        'hp': 1,
        'max_hp': 1,
        'temp_hp': 0,
        'ac': 10,
        'speed': 30,
        'initiative_bonus': 0,
        'ability_scores': {},
        'ability_mods': {},
        'saves': {},
        'skills': {},
        'attacks': [Attack('Атака', 0, 1, 'd4', 0, '', 5, False)],
        'special_actions': [],
        'conditions': [],
        'exhaustion': 0,
        'race': None,
        'class_name': None,
        'level': None,
    }
    if not isinstance(snapshot, dict):
        return fields

    hp = snapshot.get('hp') or {}
    fields['max_hp'] = max(1, _as_int(hp.get('max'), 1))
    fields['hp'] = max(0, _as_int(hp.get('current'), fields['max_hp']))
    fields['temp_hp'] = max(0, _as_int(hp.get('temp'), 0))
    if snapshot.get('ac') is not None:
        fields['ac'] = max(1, _as_int(snapshot.get('ac'), 10))
    if snapshot.get('speed') is not None:
        fields['speed'] = max(0, _as_int(snapshot.get('speed'), 30))
    if snapshot.get('initiative') is not None:
        fields['initiative_bonus'] = _as_int(snapshot.get('initiative'), 0)

    attributes = snapshot.get('attributes') or {}
    for key in ABILITY_KEYS:
        item = attributes.get(key)
        if isinstance(item, dict):
            if item.get('score') is not None:
                fields['ability_scores'][key] = _as_int(item.get('score'), 10)
            if item.get('modifier') is not None:
                fields['ability_mods'][key] = _as_int(item.get('modifier'), 0)
        elif isinstance(item, (int, float)):
            fields['ability_scores'][key] = int(item)

    saves = snapshot.get('saves') or {}
    for key, item in saves.items():
        label = SAVE_RU.get(key, str(key))
        if isinstance(item, dict) and item.get('modifier') is not None:
            modifier = _as_int(item.get('modifier'), 0)
            fields['saves'][label] = f'{modifier:+d}'
        elif isinstance(item, (int, float)):
            fields['saves'][label] = f'{int(item):+d}'

    for item in snapshot.get('skills') or []:
        if isinstance(item, dict) and item.get('label'):
            modifier = _as_int(item.get('modifier'), 0)
            fields['skills'][str(item['label'])] = f'{modifier:+d}'

    fields['attacks'] = _attacks_from_snapshot(snapshot)
    fields['special_actions'] = _spells_from_snapshot(snapshot)
    fields['race'] = snapshot.get('race')
    fields['class_name'] = snapshot.get('class')
    fields['level'] = snapshot.get('level')
    fields['exhaustion'] = max(0, _as_int(snapshot.get('exhaustion'), 0))

    seen = []
    for status in snapshot.get('statuses') or []:
        if isinstance(status, dict) and status.get('kind') == 'condition':
            cid = condition_id_of(status.get('id') or status.get('name'))
            if cid and cid not in seen:
                seen.append(cid)
    for raw in snapshot.get('conditions') or []:
        cid = condition_id_of(raw)
        if cid and cid not in seen:
            seen.append(cid)
    fields['conditions'] = seen
    return fields


def enemy_from_fields(fields, *, side=0, existing=None) -> Enemy:
    fields = fields or {}
    name = fields.get('name') or 'Персонаж LSS'
    if existing is None:
        enemy = Enemy(name, fields.get('max_hp') or 1, fields.get('ac') or 10,
                      list(fields.get('attacks') or []), side)
    else:
        enemy = existing
        enemy.name = name
        enemy.attacks = list(fields.get('attacks') or enemy.attacks)
        enemy.side = side if side is not None else enemy.side
    apply_fields(enemy, fields)
    return enemy


def apply_fields(enemy, fields):
    """Накладывает снимок на уже существующее существо, не меняя клетку и uid."""
    if enemy is None or not fields:
        return enemy
    enemy.name = fields.get('name') or enemy.name
    enemy.max_hp = max(1, int(fields.get('max_hp') or enemy.max_hp or 1))
    enemy.hp = max(0, min(enemy.max_hp, int(fields.get('hp') if fields.get('hp') is not None else enemy.hp)))
    enemy.temp_hp = max(0, int(fields.get('temp_hp') or 0))
    enemy.ac = int(fields.get('ac') or enemy.ac or 10)
    enemy.speed = int(fields.get('speed') if fields.get('speed') is not None else enemy.speed)
    enemy.initiative_bonus = int(fields.get('initiative_bonus') or 0)
    enemy.alive = enemy.hp > 0
    enemy.ability_scores = dict(fields.get('ability_scores') or {})
    enemy.ability_mods = dict(fields.get('ability_mods') or {})
    enemy.saves = dict(fields.get('saves') or {})
    enemy.skills = dict(fields.get('skills') or {})
    if fields.get('attacks'):
        enemy.attacks = list(fields['attacks'])
    enemy.special_actions = list(fields.get('special_actions') or [])
    if fields.get('color'):
        enemy.token_color = fields['color']
    if fields.get('character_id'):
        enemy.lss_character_id = fields['character_id']
    enemy.lss_freshness = fields.get('freshness')
    if fields.get('race') or fields.get('class_name'):
        bits = [str(item) for item in (fields.get('race'), fields.get('class_name'),
                                       fields.get('level')) if item not in (None, '')]
        enemy.type = ' '.join(bits) or enemy.type
    _apply_conditions(enemy, fields.get('conditions') or [], fields.get('exhaustion') or 0)
    enemy.notify()
    return enemy


def _apply_conditions(enemy, condition_ids, exhaustion):
    clear_conditions(enemy)
    for cid in condition_ids:
        if cid == 'exhaustion':
            continue
        apply_condition(enemy, cid, note='LSS')
    if exhaustion:
        set_exhaustion(enemy, int(exhaustion))


def _roll_total(roll) -> str:
    if not isinstance(roll, dict):
        return ''
    record = roll.get('record') if isinstance(roll.get('record'), dict) else roll
    total = record.get('total', roll.get('total'))
    formula = record.get('formula') or roll.get('formula') or record.get('notation') or ''
    intent = record.get('intent') or roll.get('intent') or ''
    parts = []
    if formula:
        parts.append(str(formula))
    if total is not None:
        parts.append(f'= {total}')
    if intent and intent != 'normal':
        parts.append({'advantage': 'преимущество', 'disadvantage': 'помеха'}.get(intent, str(intent)))
    natural = record.get('natural', roll.get('natural'))
    if natural is not None:
        parts.append(f'кость {natural}')
    return ' '.join(parts).strip()


def format_roll_event(payload, character_name=None) -> str:
    payload = payload or {}
    who = character_name or payload.get('characterId') or 'Персонаж'
    roll = payload.get('roll') or {}
    display = roll.get('display') if isinstance(roll, dict) else None
    title = ''
    if isinstance(display, dict):
        title = display.get('title') or display.get('kindLabel') or ''
    detail = _roll_total(roll)
    bits = [f'LSS: {who} бросает']
    if title:
        bits.append(str(title))
    if detail:
        bits.append(detail)
    return ' · '.join(bits)


def format_spell_event(payload, character_name=None) -> str:
    payload = payload or {}
    who = character_name or payload.get('characterId') or 'Персонаж'
    spell = payload.get('spell') or {}
    name = spell.get('name') or spell.get('id') or 'заклинание'
    level = spell.get('castLevel', spell.get('level'))
    payment = {
        'spells': 'ячейка',
        'spellsPact': 'ячейка договора',
        'charge': 'заряд',
        'ritual': 'ритуал',
        'none': 'без ячейки',
    }.get(spell.get('payment'), spell.get('payment') or '')
    bits = [f'LSS: {who} сотворяет «{name}»']
    if level is not None:
        bits.append(f'уровень {level}')
    if payment:
        bits.append(str(payment))
    rolls = payload.get('rolls') or []
    roll_bits = [_roll_total(item) for item in rolls if _roll_total(item)]
    if roll_bits:
        bits.append('; '.join(roll_bits))
    return ' · '.join(bits)


def command_status_text(receipt) -> str:
    receipt = receipt or {}
    phase = receipt.get('phase') or ''
    code = receipt.get('code') or ''
    labels = {
        'queued': 'команда в очереди',
        'claimed': 'команда выполняется',
        'saved': 'лист сохранён',
        'unchanged': 'лист не изменился',
        'rejected': 'команда отклонена',
        'unknown': 'итог команды неизвестен',
        'rolled': 'бросок выполнен',
        'recorded': 'результат записан',
    }
    text = labels.get(phase, phase or 'ответ LSS')
    if phase == 'rejected' and code == 'unavailable':
        return 'LSS: лист игрока закрыт или команда сейчас недоступна'
    if code:
        return f'LSS: {text} ({code})'
    return f'LSS: {text}'
