import random
from typing import List, Tuple


def _optional_int(value):
    """Число или None. 0 — допустимое значение, пустое поле им не становится."""
    if value is None or value == '':
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None

from observer import Subject
from battle_strategies import BattleStrategy, RandomStrategy

_HP_HOOKS = []


def register_hp_hook(hook):
    """Подписка на изменение хитов. Хук не должен ронять бой."""
    if hook not in _HP_HOOKS:
        _HP_HOOKS.append(hook)


def _emit_hp(enemy, kind, amount, before, after):
    for hook in list(_HP_HOOKS):
        try:
            hook(enemy, kind, amount, before, after)
        except Exception:
            pass


class Attack:
    """Атака существа. magical=True — оружие считается магическим и пробивает
    иммунитеты вида «дробящий от немагического оружия» (RAW: Magic Weapons)."""

    def __init__(self, name: str, attack_bonus: int, damage_dice_count: int,
                 damage_dice_type: str, damage_modifier: int, damage_type: str = "",
                 range_ft: int = 5, magical: bool = False, extra_damage=None,
                 riders=None):
        self.name = name
        self.attack_bonus = attack_bonus
        self.damage_dice_count = damage_dice_count
        self.damage_dice_type = damage_dice_type
        self.damage_modifier = damage_modifier
        self.damage_type = damage_type
        self.range_ft = range_ft
        self.magical = bool(magical)
        self.extra_damage = [dict(part) for part in (extra_damage or [])]
        self.riders = [dict(part) for part in (riders or [])]

    def to_dict(self):
        return {
            'name': self.name,
            'attack_bonus': self.attack_bonus,
            'damage_dice_count': self.damage_dice_count,
            'damage_dice_type': self.damage_dice_type,
            'damage_modifier': self.damage_modifier,
            'damage_type': self.damage_type,
            'range_ft': self.range_ft,
            'magical': self.magical,
            'extra_damage': [dict(part) for part in self.extra_damage],
            'riders': [dict(part) for part in self.riders],
        }

    @classmethod
    def from_dict(cls, data):
        return cls(
            data['name'],
            data['attack_bonus'],
            data['damage_dice_count'],
            data['damage_dice_type'],
            data['damage_modifier'],
            data.get('damage_type', ''),
            data.get('range_ft', 5),
            data.get('magical', False),
            data.get('extra_damage') or None,
            data.get('riders') or None,
        )


class AttackResult:
    """Пять прежних значений плюс натуральная кость и модификатор.

    `hit, damage, total, critical, info = enemy.perform_attack(...)` работает
    как раньше: объект итерируется ровно пятью полями.
    """

    __slots__ = ('hit', 'damage', 'total', 'critical', 'info', 'natural', 'modifier',
                 'naturals', 'advantage')

    def __init__(self, hit, damage, total, critical, info, natural, modifier,
                 naturals=None, advantage='normal'):
        self.hit = bool(hit)
        self.damage = damage
        self.total = total
        self.critical = bool(critical)
        self.info = info
        self.natural = natural
        self.modifier = modifier
        self.naturals = list(naturals if naturals is not None else
                             ([natural] if natural is not None else []))
        self.advantage = advantage or 'normal'

    def __iter__(self):
        yield self.hit
        yield self.damage
        yield self.total
        yield self.critical
        yield self.info

    def __len__(self):
        return 5

    def __getitem__(self, index):
        return (self.hit, self.damage, self.total, self.critical, self.info)[index]

    def __eq__(self, other):
        if isinstance(other, AttackResult):
            return (tuple(self) == tuple(other)
                    and self.natural == other.natural
                    and self.modifier == other.modifier
                    and list(self.naturals) == list(other.naturals)
                    and self.advantage == other.advantage)
        if isinstance(other, tuple):
            return tuple(self) == tuple(other)
        return NotImplemented

    def __repr__(self):
        return (f'AttackResult(hit={self.hit}, damage={self.damage}, total={self.total}, '
                f'critical={self.critical}, info={self.info!r}, natural={self.natural}, '
                f'modifier={self.modifier}, naturals={self.naturals}, '
                f'advantage={self.advantage})')


class Enemy(Subject):
    """Существо в битве. rng — внедряемая зависимость (DI): None => модульный random."""

    def __init__(self, name: str, hp: int, ac: int, attacks: List[Attack], side: int,
                 regen=0, speed=30, rng=None):
        super().__init__()
        self.name = name
        self.max_hp = hp
        self.hp = hp
        self.ac = ac
        self.attacks = attacks
        self.side = side
        self.alive = True
        self.ignore_sides = set()
        self.strategy: BattleStrategy = RandomStrategy()
        self.regen = regen
        self.speed = speed
        self.pos = None
        self.moved_ft = 0
        self.multiattack = None
        self.ability_scores = {}
        self.ability_mods = {}
        self.saves = {}
        self.skills = {}
        self.senses = {}
        self.vulnerabilities = []
        self.resistances = []
        self.immunities = []
        self.condition_immunities = []
        self.languages = []
        self.cr = None
        self.prof_bonus = None
        self.size = None
        self.type = None
        self.traits = []
        self.legendary_actions = None
        self.legendary_resistance = None
        self.lair_actions = None
        self.special_actions = []
        self.bonus_actions = []
        self.reactions = []
        self.legendary_remaining = None
        self.legendary_resistance_remaining = None
        self.conditions = []
        self.recharge_state = {}
        self.save_immunities = []
        self.lair_index = 0
        self.lair_warned = False
        self.initiative_bonus = 0
        self.initiative_score = None
        self.initiative_locked = False
        self.initiative_natural = None
        self.initiative_tie = 0
        self.free_move = False
        self.temp_hp = 0
        self.lss_character_id = None
        self.token_color = None
        self.lss_freshness = None
        self.army_type = None
        self._rng = rng if rng is not None else random

    def take_damage(self, damage: int):
        actual_damage = max(0, damage)
        previous_hp = self.hp
        self.hp -= actual_damage
        if self.hp <= 0:
            self.alive = False
            self.hp = 0
            from conditions import clear_conditions
            clear_conditions(self)
            self.notify()
            if actual_damage:
                _emit_hp(self, 'damage', actual_damage, previous_hp, self.hp)
            return False
        elif self.hp != previous_hp:
            self.notify()
        if actual_damage:
            _emit_hp(self, 'damage', actual_damage, previous_hp, self.hp)
        return self.alive

    def perform_attack(self, attack: Attack, target_ac: int,
                       crit_mode: str = 'double_all', *, advantage=False,
                       disadvantage=False, force_crit=False) -> Tuple[bool, int, int, bool, str]:
        """Бросок атаки. crit_mode:
        'double_all' (по умолчанию, так играет стол) — крит удваивает весь урон,
        включая модификатор; 'dice_only' — кости дважды, модификатор один раз.
        Натуральная 1 всегда промах, натуральная 20 всегда попадание.
        Преимущество и помеха кидают два d20; вместе они гасятся в один бросок.
        force_crit — попадание в упор по парализованному или без сознания
        становится критом, даже если кость не 20.

        Возврат по-прежнему распаковывается в 5 значений. Натуральная кость
        и модификатор лежат в полях natural / modifier (AttackResult).
        Кости преимущества — в naturals, режим — в advantage.
        """
        from conditions import _roll_d20
        dice, mode, kept = _roll_d20(self._rng, bool(advantage), bool(disadvantage))
        natural = dice[0] if mode == 'cancel' else kept
        modifier = attack.attack_bonus
        total_attack = natural + modifier
        critical = (natural == 20)
        if natural == 1:
            hit = False
        else:
            hit = critical or total_attack >= target_ac
        if hit and force_crit:
            critical = True
        damage_info = ""
        damage = 0
        if hit:
            dice_type = int(attack.damage_dice_type.split('d')[1])
            rolls = attack.damage_dice_count
            if critical and crit_mode == 'dice_only':
                rolls *= 2
            damage = sum(self._rng.randint(1, dice_type)
                         for _ in range(rolls)) + attack.damage_modifier
            if critical and crit_mode != 'dice_only':
                damage *= 2
            damage = max(0, damage)
            damage_info = f"{damage} урона"
            if attack.damage_type:
                damage_info += f" ({attack.damage_type})"
            if getattr(attack, 'magical', False):
                damage_info += " ✦маг."
        return AttackResult(hit, damage, total_attack, critical, damage_info,
                            natural, modifier, dice, mode)

    def perform_heal(self, attack: Attack) -> int:
        """Сколько хитов восстанавливает лечение: кости + модификатор, без броска атаки."""
        dice_type = int(str(attack.damage_dice_type).split('d')[-1])
        count = max(0, int(attack.damage_dice_count))
        rolled = sum(self._rng.randint(1, dice_type) for _ in range(count))
        return max(0, rolled + int(attack.damage_modifier))

    def heal(self, amount: int) -> int:
        """Лечит живое существо, не выше max_hp. Возвращает фактически полученное."""
        if not self.alive:
            return 0
        from conditions import effective_max_hp
        amount = max(0, int(amount))
        before = self.hp
        self.hp = min(effective_max_hp(self), self.hp + amount)
        gained = self.hp - before
        if gained:
            self.notify()
            _emit_hp(self, 'heal', gained, before, self.hp)
        return gained

    def regenerate(self):
        if self.alive and self.regen > 0:
            prev_hp = self.hp
            self.hp = min(self.max_hp, self.hp + self.regen)
            if self.hp != prev_hp:
                self.notify()
                _emit_hp(self, 'heal', self.hp - prev_hp, prev_hp, self.hp)

    def to_dict(self):
        return {
            'name': self.name, 'max_hp': self.max_hp, 'hp': self.hp, 'ac': self.ac,
            'attacks': [a.to_dict() for a in self.attacks],
            'side': self.side, 'alive': self.alive,
            'ignore_sides': list(self.ignore_sides),
            'strategy_type': self.strategy.__class__.__name__,
            'regen': self.regen, 'speed': self.speed, 'pos': self.pos,
            'multiattack': self.multiattack,
            'ability_scores': self.ability_scores, 'ability_mods': self.ability_mods,
            'saves': self.saves, 'skills': self.skills, 'senses': self.senses,
            'vulnerabilities': self.vulnerabilities, 'resistances': self.resistances,
            'immunities': self.immunities, 'condition_immunities': self.condition_immunities,
            'languages': self.languages, 'cr': self.cr, 'prof_bonus': self.prof_bonus,
            'size': self.size, 'type': self.type, 'traits': self.traits,
            'legendary_actions': self.legendary_actions,
            'legendary_resistance': self.legendary_resistance,
            'lair_actions': self.lair_actions,
            'special_actions': self.special_actions,
            'bonus_actions': self.bonus_actions,
            'reactions': self.reactions,
            'legendary_remaining': self.legendary_remaining,
            'legendary_resistance_remaining': self.legendary_resistance_remaining,
            'conditions': [dict(item) for item in (self.conditions or [])],
            'recharge_state': {key: dict(value) for key, value in
                               (self.recharge_state or {}).items()},
            'save_immunities': list(self.save_immunities or []),
            'lair_index': int(self.lair_index or 0),
            'lair_warned': bool(self.lair_warned),
            'initiative_bonus': int(getattr(self, 'initiative_bonus', 0) or 0),
            'initiative_score': _optional_int(getattr(self, 'initiative_score', None)),
            'initiative_locked': bool(getattr(self, 'initiative_locked', False)),
            'initiative_natural': _optional_int(getattr(self, 'initiative_natural', None)),
            'initiative_tie': int(getattr(self, 'initiative_tie', 0) or 0),
            'free_move': bool(getattr(self, 'free_move', False)),
            'temp_hp': int(getattr(self, 'temp_hp', 0) or 0),
            'lss_character_id': getattr(self, 'lss_character_id', None) or None,
            'token_color': getattr(self, 'token_color', None) or None,
            'lss_freshness': getattr(self, 'lss_freshness', None) or None,
            'army_type': getattr(self, 'army_type', None) or None,
        }

    @classmethod
    def from_dict(cls, data):
        enemy = cls(data['name'], data['max_hp'], data['ac'],
                    [Attack.from_dict(a) for a in data['attacks']],
                    data['side'], data.get('regen', 0))
        enemy.hp = data['hp']
        enemy.alive = data['alive']
        enemy.ignore_sides = set(data['ignore_sides'])
        enemy.speed = data.get('speed', 30)
        enemy.pos = data.get('pos')
        enemy.multiattack = data.get('multiattack')
        enemy.ability_scores = dict(data.get('ability_scores') or {})
        enemy.ability_mods = dict(data.get('ability_mods') or {})
        enemy.saves = dict(data.get('saves') or {})
        enemy.skills = dict(data.get('skills') or {})
        enemy.senses = dict(data.get('senses') or {})
        enemy.vulnerabilities = list(data.get('vulnerabilities') or [])
        enemy.resistances = list(data.get('resistances') or [])
        enemy.immunities = list(data.get('immunities') or [])
        enemy.condition_immunities = list(data.get('condition_immunities') or [])
        enemy.languages = list(data.get('languages') or [])
        enemy.cr = data.get('cr')
        enemy.prof_bonus = data.get('prof_bonus')
        enemy.size = data.get('size')
        enemy.type = data.get('type')
        enemy.traits = [dict(tr) for tr in (data.get('traits') or [])]
        enemy.legendary_actions = data.get('legendary_actions')
        enemy.legendary_resistance = data.get('legendary_resistance')
        enemy.lair_actions = data.get('lair_actions')
        enemy.special_actions = list(data.get('special_actions') or [])
        enemy.bonus_actions = list(data.get('bonus_actions') or [])
        enemy.reactions = list(data.get('reactions') or [])
        enemy.legendary_remaining = data.get('legendary_remaining')
        enemy.legendary_resistance_remaining = data.get('legendary_resistance_remaining')
        enemy.conditions = [dict(item) for item in (data.get('conditions') or [])]
        enemy.recharge_state = {
            key: dict(value) for key, value in (data.get('recharge_state') or {}).items()
        }
        enemy.save_immunities = list(data.get('save_immunities') or [])
        enemy.lair_index = int(data.get('lair_index') or 0)
        enemy.lair_warned = bool(data.get('lair_warned') or False)
        try:
            enemy.initiative_bonus = int(data.get('initiative_bonus') or 0)
        except (TypeError, ValueError):
            enemy.initiative_bonus = 0
        enemy.initiative_score = _optional_int(data.get('initiative_score'))
        enemy.initiative_locked = bool(data.get('initiative_locked') or False)
        enemy.initiative_natural = _optional_int(data.get('initiative_natural'))
        try:
            enemy.initiative_tie = int(data.get('initiative_tie') or 0)
        except (TypeError, ValueError):
            enemy.initiative_tie = 0
        enemy.free_move = bool(data.get('free_move') or False)
        try:
            enemy.temp_hp = max(0, int(data.get('temp_hp') or 0))
        except (TypeError, ValueError):
            enemy.temp_hp = 0
        enemy.lss_character_id = data.get('lss_character_id') or None
        enemy.token_color = data.get('token_color') or None
        enemy.lss_freshness = data.get('lss_freshness') or None
        enemy.army_type = data.get('army_type') or None

        strategy_type = data.get('strategy_type', 'RandomStrategy')
        from battle_strategies import (AggressiveStrategy, DefensiveStrategy,
                                       RandomStrategy, SupportStrategy)
        enemy.strategy = {
            'AggressiveStrategy': AggressiveStrategy,
            'DefensiveStrategy': DefensiveStrategy,
            'SupportStrategy': SupportStrategy,
        }.get(strategy_type, RandomStrategy)()
        return enemy