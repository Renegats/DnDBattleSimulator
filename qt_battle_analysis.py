"""Окно «Разбор боя»: карта снимка хода, карточка решения и сводка.

Рисует поле через QPainter по сохранённому снимку, без живых объектов боя.
"""
from PyQt6.QtCore import Qt, QRectF, QPointF
from PyQt6.QtGui import QBrush, QColor, QPainter, QPen, QPolygonF
from PyQt6.QtWidgets import (QAbstractItemView, QComboBox, QDialog, QHBoxLayout,
                             QHeaderView, QLabel, QPushButton, QSlider,
                             QSplitter, QTabWidget, QTableWidget,
                             QTableWidgetItem, QTextEdit, QVBoxLayout, QWidget)

from creature_size import size_cells
from decision_trace import summarize_events
from qt_map_view import SIDE_PALETTES
from qt_theme import current_palette

CELL = 22


def _palette():
    try:
        return current_palette()
    except Exception:
        return {
            'bg': '#36393f', 'fg': '#dcddde', 'fg_muted': '#96989d',
            'accent': '#5865f2', 'canvas_map': '#2b2d31', 'canvas_grid': '#383b40',
        }


class AnalysisMapView(QWidget):
    """Снимок хода: токены, зона хода, досягаемость, путь и линии к целям."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('analysis_map')
        self.setMinimumSize(360, 280)
        self._turn = None
        self._snapshot = None

    def set_turn(self, turn):
        self._turn = turn or {}
        self._snapshot = (turn or {}).get('snapshot') or {}
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        try:
            pal = _palette()
            painter.fillRect(self.rect(), QColor(pal.get('canvas_map', '#2b2d31')))
            snap = self._snapshot or {}
            width = int(snap.get('width') or 0)
            height = int(snap.get('height') or 0)
            if width <= 0 or height <= 0:
                painter.setPen(QColor(pal.get('fg_muted', '#96989d')))
                painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter,
                                 'Нет снимка карты для этого хода')
                return
            cell = max(8, min(CELL, (self.width() - 16) // max(1, width),
                              (self.height() - 16) // max(1, height)))
            ox = max(8, (self.width() - width * cell) // 2)
            oy = max(8, (self.height() - height * cell) // 2)

            def center(pos, size=1.0):
                if not pos:
                    return None
                return QPointF(ox + (float(pos[0]) + size / 2.0) * cell,
                               oy + (float(pos[1]) + size / 2.0) * cell)

            painter.setPen(QPen(QColor(pal.get('canvas_grid', '#383b40')), 1))
            for x in range(width + 1):
                painter.drawLine(ox + x * cell, oy, ox + x * cell, oy + height * cell)
            for y in range(height + 1):
                painter.drawLine(ox, oy + y * cell, ox + width * cell, oy + y * cell)

            for item in snap.get('terrain') or []:
                if not item or len(item) < 3:
                    continue
                kind = item[2]
                color = {
                    'wall': QColor(74, 81, 96, 200),
                    'difficult': QColor(138, 154, 74, 90),
                    'water': QColor(46, 134, 171, 110),
                }.get(kind, QColor(120, 120, 120, 80))
                painter.fillRect(QRectF(ox + int(item[0]) * cell, oy + int(item[1]) * cell,
                                        cell, cell), color)

            turn = self._turn or {}
            actor_uid = turn.get('actor_uid')
            actor = None
            by_uid = {}
            for creature in snap.get('creatures') or []:
                by_uid[creature.get('uid')] = creature
                if creature.get('uid') == actor_uid or (
                        actor is None and creature.get('name') == turn.get('actor')):
                    actor = creature

            if actor and actor.get('pos'):
                remaining = int((turn.get('movement') or {}).get(
                    'remaining_ft', turn.get('remaining_ft_start') or 0) or 0)
                # Зона хода — оставшаяся скорость на НАЧАЛО хода, как на карточке.
                remaining = int(turn.get('remaining_ft_start') or remaining or 0)
                reach = int(turn.get('reach_ft') or 5)
                ax, ay = actor['pos']
                size = size_cells(actor.get('size'))
                painter.setBrush(QBrush(QColor(52, 152, 219, 40)))
                painter.setPen(Qt.PenStyle.NoPen)
                steps = max(0, remaining // 5)
                for dx in range(-steps, steps + 1):
                    for dy in range(-steps, steps + 1):
                        if max(abs(dx), abs(dy)) > steps:
                            continue
                        painter.drawRect(QRectF(
                            ox + (ax + dx) * cell, oy + (ay + dy) * cell, cell, cell))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(QColor('#f1c40f'), 2, Qt.PenStyle.DashLine))
                reach_cells = max(1, reach // 5)
                painter.drawEllipse(
                    center(actor['pos'], size),
                    (reach_cells + size / 2.0) * cell,
                    (reach_cells + size / 2.0) * cell)

            colors = SIDE_PALETTES['classic']
            for creature in snap.get('creatures') or []:
                pos = creature.get('pos')
                if not pos:
                    continue
                size = size_cells(creature.get('size'))
                side = int(creature.get('side') or 0)
                color = QColor(colors[side % len(colors)])
                if not creature.get('alive', True):
                    color.setAlpha(90)
                painter.setBrush(QBrush(color))
                pen = QPen(QColor('#ffffff') if creature.get('uid') == actor_uid
                           else QColor('#111111'), 2 if creature.get('uid') == actor_uid else 1)
                painter.setPen(pen)
                painter.drawEllipse(QRectF(ox + pos[0] * cell + 1, oy + pos[1] * cell + 1,
                                           size * cell - 2, size * cell - 2))
                painter.setPen(QColor('#ffffff'))
                font = painter.font()
                font.setPointSize(7)
                painter.setFont(font)
                hp = f"{creature.get('hp', 0)}"
                painter.drawText(
                    QRectF(ox + pos[0] * cell, oy + pos[1] * cell, size * cell, size * cell),
                    Qt.AlignmentFlag.AlignCenter, hp)

            if actor and actor.get('pos'):
                origin = center(actor['pos'], size_cells(actor.get('size')))
                chosen_uid = (turn.get('chosen') or {}).get('target_uid')
                chosen_name = (turn.get('chosen') or {}).get('target')
                for row in turn.get('target_candidates') or []:
                    dest_c = by_uid.get(row.get('target_uid'))
                    if dest_c is None:
                        dest_c = next((c for c in snap.get('creatures') or []
                                       if c.get('name') == row.get('target')), None)
                    if not dest_c or not dest_c.get('pos') or origin is None:
                        continue
                    dest = center(dest_c['pos'], size_cells(dest_c.get('size')))
                    chosen = bool(row.get('chosen')) or dest_c.get('uid') == chosen_uid \
                        or dest_c.get('name') == chosen_name
                    pen = QPen(QColor('#2ecc71') if chosen else QColor('#95a5a6'),
                               2.4 if chosen else 1.2,
                               Qt.PenStyle.SolidLine if chosen else Qt.PenStyle.DashLine)
                    painter.setPen(pen)
                    painter.drawLine(origin, dest)
                    score = row.get('score')
                    if score is not None:
                        mid = QPointF((origin.x() + dest.x()) / 2, (origin.y() + dest.y()) / 2)
                        painter.drawText(mid, str(score))

            path = ((turn.get('movement') or {}).get('path')
                    or (turn.get('movement') or {}).get('steps'))
            points = []
            if isinstance(path, list) and path and isinstance(path[0], dict):
                for step in path:
                    for point in step.get('path') or []:
                        points.append(point)
            elif isinstance(path, list):
                points = path
            if len(points) >= 2:
                painter.setPen(QPen(QColor('#3498db'), 2.5))
                prev = None
                for point in points:
                    cur = center(point, 1.0)
                    if prev is not None and cur is not None:
                        painter.drawLine(prev, cur)
                    prev = cur
                if prev is not None:
                    label = (turn.get('movement') or {}).get('label') or ''
                    painter.setPen(QColor('#ecf0f1'))
                    painter.drawText(prev + QPointF(6, -6), label)
                    painter.setBrush(QBrush(QColor('#3498db')))
                    painter.drawPolygon(QPolygonF([
                        prev, prev + QPointF(-8, -4), prev + QPointF(-8, 4)]))
        finally:
            painter.end()


class DamageChart(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('analysis_damage_chart')
        self.setMinimumHeight(160)
        self._pairs = []

    def set_series(self, mapping):
        items = []
        for key, value in (mapping or {}).items():
            try:
                items.append((int(key), float(value)))
            except (TypeError, ValueError):
                continue
        items.sort()
        self._pairs = items
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        try:
            pal = _palette()
            painter.fillRect(self.rect(), QColor(pal.get('bg', '#36393f')))
            if not self._pairs:
                painter.setPen(QColor(pal.get('fg_muted', '#96989d')))
                painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, 'Нет данных урона')
                return
            rect = QRectF(self.rect().adjusted(28, 12, -12, -24))
            peak = max(value for _rnd, value in self._pairs) or 1
            painter.setPen(QColor(pal.get('fg_muted', '#96989d')))
            painter.drawLine(int(rect.left()), int(rect.bottom()),
                             int(rect.right()), int(rect.bottom()))
            gap = 4.0
            bar_w = max(2.0, (rect.width() - gap * (len(self._pairs) - 1)) / len(self._pairs))
            accent = QColor(pal.get('accent', '#5865f2'))
            for index, (rnd, value) in enumerate(self._pairs):
                height = rect.height() * (value / peak)
                left = rect.left() + index * (bar_w + gap)
                painter.fillRect(QRectF(left, rect.bottom() - height, bar_w, height), accent)
                painter.setPen(QColor(pal.get('fg', '#dcddde')))
                painter.drawText(QRectF(left - 4, rect.bottom() + 2, bar_w + 8, 16),
                                 Qt.AlignmentFlag.AlignHCenter, str(rnd))
        finally:
            painter.end()


class BattleAnalysisWindow(QDialog):
    """Немодальный разбор: таймлайн ходов, карта, карточка решения, сводка."""

    def __init__(self, host, parent=None):
        super().__init__(parent or host)
        self.host = host
        self.setObjectName('battle_analysis')
        self.setWindowTitle('Разбор боя')
        self.setModal(False)
        self.resize(1180, 760)
        self._index = 0

        root = QVBoxLayout(self)
        self.tabs = QTabWidget()
        self.tabs.setObjectName('analysis_tabs')
        root.addWidget(self.tabs, 1)

        turns_page = QWidget()
        turns_lay = QVBoxLayout(turns_page)
        split = QSplitter(Qt.Orientation.Horizontal)
        left = QWidget()
        left_lay = QVBoxLayout(left)
        left_lay.setContentsMargins(0, 0, 0, 0)
        self.map_view = AnalysisMapView()
        left_lay.addWidget(self.map_view, 1)
        legend = QLabel(
            'Легенда: синяя заливка — оставшаяся скорость · жёлтый пунктир — досягаемость · '
            'синяя стрелка — путь (потрачено/скорость) · зелёная линия — выбранная цель · '
            'серая — отвергнутая цель')
        legend.setWordWrap(True)
        legend.setProperty('role', 'muted')
        left_lay.addWidget(legend)
        split.addWidget(left)

        right = QWidget()
        right_lay = QVBoxLayout(right)
        right_lay.setContentsMargins(0, 0, 0, 0)
        self.card = QTextEdit()
        self.card.setObjectName('analysis_card')
        self.card.setReadOnly(True)
        right_lay.addWidget(self.card, 1)
        self.toggle_table = QPushButton('Показать оценённые варианты')
        self.toggle_table.setObjectName('analysis_toggle_table')
        self.toggle_table.setCheckable(True)
        self.toggle_table.toggled.connect(self._toggle_table)
        right_lay.addWidget(self.toggle_table)
        self.table = QTableWidget(0, 7)
        self.table.setObjectName('analysis_table')
        self.table.setHorizontalHeaderLabels([
            'Вариант', 'Цель', 'Шанс попадания', 'Ожидаемый урон',
            'Шанс убить', 'Движение', 'Оценка'])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.hide()
        right_lay.addWidget(self.table, 1)
        split.addWidget(right)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        turns_lay.addWidget(split, 1)

        nav = QHBoxLayout()
        self.btn_first = QPushButton('⏮')
        self.btn_prev = QPushButton('◀')
        self.btn_next = QPushButton('▶')
        self.btn_last = QPushButton('⏭')
        for button, name in (
                (self.btn_first, 'analysis_first'),
                (self.btn_prev, 'analysis_prev'),
                (self.btn_next, 'analysis_next'),
                (self.btn_last, 'analysis_last')):
            button.setObjectName(name)
            button.setFixedWidth(40)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setObjectName('analysis_slider')
        self.slider.setMinimum(0)
        self.slider.valueChanged.connect(self._on_slider)
        self.turn_label = QLabel('Раунд — · Ход —')
        self.turn_label.setObjectName('analysis_turn_label')
        nav.addWidget(self.btn_first)
        nav.addWidget(self.btn_prev)
        nav.addWidget(self.slider, 1)
        nav.addWidget(self.btn_next)
        nav.addWidget(self.btn_last)
        nav.addWidget(self.turn_label)
        turns_lay.addLayout(nav)
        self.tabs.addTab(turns_page, 'Ходы')

        summary = QWidget()
        sum_lay = QVBoxLayout(summary)
        self.summary_text = QTextEdit()
        self.summary_text.setObjectName('analysis_summary')
        self.summary_text.setReadOnly(True)
        sum_lay.addWidget(self.summary_text, 1)
        filters = QHBoxLayout()
        filters.addWidget(QLabel('Сторона / существо'))
        self.chart_side = QComboBox()
        self.chart_side.setObjectName('analysis_chart_side')
        self.chart_creature = QComboBox()
        self.chart_creature.setObjectName('analysis_chart_creature')
        filters.addWidget(self.chart_side, 1)
        filters.addWidget(self.chart_creature, 1)
        sum_lay.addLayout(filters)
        self.chart = DamageChart()
        sum_lay.addWidget(self.chart)
        self.tabs.addTab(summary, 'Сводка')

        close = QPushButton('Закрыть')
        close.clicked.connect(self.close)
        root.addWidget(close, 0, Qt.AlignmentFlag.AlignRight)

        self.btn_first.clicked.connect(lambda: self.goto_turn(0))
        self.btn_prev.clicked.connect(lambda: self.goto_turn(self._index - 1))
        self.btn_next.clicked.connect(lambda: self.goto_turn(self._index + 1))
        self.btn_last.clicked.connect(lambda: self.goto_turn(self.turn_count() - 1))
        self.chart_side.currentIndexChanged.connect(self._refresh_chart)
        self.chart_creature.currentIndexChanged.connect(self._refresh_chart)

    def tracer(self):
        host = self.host
        tracer = getattr(host, 'tracer', None)
        if tracer is None:
            engine = getattr(host, 'engine', None)
            tracer = getattr(engine, 'tracer', None) if engine is not None else None
        return tracer

    def turns(self):
        tracer = self.tracer()
        return list(getattr(tracer, 'turns', None) or [])

    def turn_count(self):
        return len(self.turns())

    def reload(self):
        count = self.turn_count()
        self.slider.blockSignals(True)
        self.slider.setMaximum(max(0, count - 1))
        if count:
            self._index = min(self._index, count - 1)
            self.slider.setValue(self._index)
        else:
            self._index = 0
            self.slider.setValue(0)
        self.slider.blockSignals(False)
        self._fill_filters()
        self._show_turn()
        self._show_summary()

    def goto_turn(self, index):
        count = self.turn_count()
        if count <= 0:
            self._index = 0
            self._show_turn()
            return
        self._index = max(0, min(int(index), count - 1))
        self.slider.blockSignals(True)
        self.slider.setValue(self._index)
        self.slider.blockSignals(False)
        self._show_turn()

    def jump_to_event(self, event):
        tracer = self.tracer()
        if tracer is None:
            self.reload()
            return
        self.reload()
        self.goto_turn(tracer.turn_for_event(event))
        self.tabs.setCurrentIndex(0)
        self.show()
        self.raise_()
        self.activateWindow()

    def _on_slider(self, value):
        self._index = int(value)
        self._show_turn()

    def _toggle_table(self, on):
        self.table.setVisible(bool(on))
        self.toggle_table.setText(
            'Скрыть оценённые варианты' if on else 'Показать оценённые варианты')

    def _show_turn(self):
        turns = self.turns()
        if not turns:
            self.map_view.set_turn(None)
            self.card.setPlainText('Раундов ещё не проводилось — проведите бой и откройте разбор.')
            self.turn_label.setText('Раунд — · Ход —')
            self.table.setRowCount(0)
            return
        turn = turns[self._index]
        self.map_view.set_turn(turn)
        rnd = turn.get('round') or '—'
        k = turn.get('turn_index') or (self._index + 1)
        total = turn.get('initiative_count') or len(
            [item for item in turns if item.get('round') == turn.get('round')])
        actor = turn.get('actor') or '—'
        manual = ' · ручной ход' if turn.get('manual') else ''
        self.turn_label.setText(f'Раунд {rnd} · Ход {k}/{total} · {actor}{manual}')
        self.card.setPlainText(self._card_text(turn))
        self._fill_table(turn)

    def _card_text(self, turn):
        lines = []
        if turn.get('manual'):
            lines.append('Ручной ход: решения ИИ нет, ниже только то, что было сделано.')
        chosen = turn.get('chosen') or {}
        decision = turn.get('decision') or {}
        lines.append(f"Действующий: {turn.get('actor') or '—'}")
        lines.append(
            f"Инициатива: место {turn.get('initiative_pos') or '—'} "
            f"(итог {turn.get('initiative_total')})")
        lines.append(f"Выбрано: {chosen.get('action') or '—'} → {chosen.get('target') or '—'}")
        if chosen.get('reason'):
            lines.append(f"Почему цель: {chosen.get('reason')}")
        if chosen.get('attack_reason'):
            lines.append(f"Почему атака: {chosen.get('attack_reason')}")
        if decision.get('move_reason') or decision.get('move_intent'):
            lines.append(
                f"Движение: {decision.get('move_intent') or '—'} · "
                f"{decision.get('move_reason') or ''}".rstrip(' ·'))
        movement = turn.get('movement') or {}
        if movement.get('label'):
            lines.append(f"Путь: {movement.get('label')} "
                         f"(осталось {movement.get('remaining_ft', '—')} фт)")
        rejected = turn.get('rejected') or []
        if rejected:
            lines.append('')
            lines.append('Отвергнутые варианты:')
            for item in rejected:
                lines.append(f"  • {item.get('option') or '—'}: {item.get('reason') or ''}")
        strikes = turn.get('strikes') or []
        if strikes:
            lines.append('')
            lines.append('Удары:')
            for strike in strikes:
                note = strike.get('note') or ''
                died = ' · цель пала' if strike.get('target_died') else ''
                moved = f" · сдвиг {strike.get('moved_ft')} фт" if strike.get('moved_ft') else ''
                lines.append(
                    f"  {strike.get('index')}. {strike.get('attack') or '—'} → "
                    f"{strike.get('target') or '—'}{died}{moved}"
                    + (f' · {note}' if note else ''))
                for event in strike.get('events') or []:
                    if event.get('text'):
                        lines.append(f"      {event.get('text')}")
        if turn.get('incapacitated'):
            lines.append('Ход пропущен: существо недееспособно.')
        return '\n'.join(lines)

    def _fill_table(self, turn):
        rows = list(turn.get('candidates') or [])
        self.table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            values = [
                row.get('option') or '—',
                row.get('target') or '—',
                _pct(row.get('to_hit')),
                _num(row.get('expected_damage')),
                _pct(row.get('kill_chance')),
                _move_cell(row.get('move_ft')),
                _num(row.get('score')),
            ]
            for column, text in enumerate(values):
                item = QTableWidgetItem(str(text))
                if row.get('chosen'):
                    item.setBackground(QColor('#1e8449'))
                    item.setForeground(QColor('#ffffff'))
                self.table.setItem(index, column, item)

    def _fill_filters(self):
        self.chart_side.blockSignals(True)
        self.chart_creature.blockSignals(True)
        self.chart_side.clear()
        self.chart_creature.clear()
        self.chart_side.addItem('Все стороны', None)
        names = list(getattr(self.host, 'side_names', None) or [])
        for index, name in enumerate(names):
            self.chart_side.addItem(str(name), index)
        self.chart_creature.addItem('Все существа', None)
        seen = set()
        for turn in self.turns():
            for creature in (turn.get('snapshot') or {}).get('creatures') or []:
                name = creature.get('name')
                if name and name not in seen:
                    seen.add(name)
                    self.chart_creature.addItem(name, name)
        self.chart_side.blockSignals(False)
        self.chart_creature.blockSignals(False)

    def _battle_summary(self):
        host = self.host
        tracer = self.tracer()
        events = getattr(host, 'battle_events', None) or []
        if tracer is not None and tracer.aggregates:
            agg = dict(tracer.aggregates)
            extra = summarize_events(events)
            if not agg.get('attacks') and extra.get('attacks'):
                agg = extra
        else:
            agg = summarize_events(events)
        return agg

    def _show_summary(self):
        agg = self._battle_summary()
        lines = ['Одиночный бой', '']
        lines.extend(_summary_lines(agg, getattr(self.host, 'side_names', None)))
        report = getattr(self.host, 'last_batch_report', None)
        lines.append('')
        lines.append('Последняя серия Monte Carlo')
        lines.append('')
        if report is None:
            lines.append('Серия ещё не запускалась.')
        else:
            lines.append(f'Боёв: {report.battles_done} из {report.battles_requested}')
            for side in report.sides:
                lines.append(
                    f'{side.name}: побед {side.count} ({side.rate * 100:.1f}%)')
            lines.append(f'Ничьи: {report.draw.count} ({report.draw.rate * 100:.1f}%)')
            analysis = getattr(report, 'analysis', None) or {}
            if analysis:
                lines.extend(_summary_lines(analysis, [side.name for side in report.sides],
                                            monte=True))
        self.summary_text.setPlainText('\n'.join(lines))
        self._refresh_chart()

    def _refresh_chart(self):
        agg = self._battle_summary()
        report = getattr(self.host, 'last_batch_report', None)
        source = agg
        if self.tabs.currentIndex() == 1 and report is not None and getattr(report, 'analysis', None):
            # На сводке показываем одиночный бой, если он есть; иначе серию.
            if not agg.get('damage_by_round'):
                source = report.analysis
        creature = self.chart_creature.currentData()
        side = self.chart_side.currentData()
        mapping = source.get('damage_by_round') or {}
        if creature:
            mapping = (source.get('damage_by_round_creature') or {}).get(creature) or {}
        elif side is not None:
            mapping = (source.get('damage_by_round_side') or {}).get(str(side)) or {}
        self.chart.set_series(mapping)


def _pct(value):
    if value is None:
        return '—'
    try:
        return f'{float(value) * 100:.0f}%'
    except (TypeError, ValueError):
        return '—'


def _num(value):
    if value is None:
        return '—'
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if abs(number - round(number)) < 1e-9:
        return str(int(round(number)))
    return f'{number:.1f}'


def _move_cell(value):
    if value is None:
        return '—'
    try:
        return f'{int(value)} фт'
    except (TypeError, ValueError):
        return str(value)


def _summary_lines(agg, side_names=None, monte=False):
    names = list(side_names or [])
    lines = []
    prefix = 'среднее ' if monte else ''
    winner = agg.get('winner')
    if winner:
        lines.append(f'Победитель: {winner}')
    attacks = int(agg.get('attacks') or 0)
    misses = int(agg.get('misses') or 0)
    lines.append(f'Атак: {attacks}, промахов: {misses}')
    rates = agg.get('miss_rate_by_side') or {}
    if rates:
        bits = []
        for side, rate in rates.items():
            label = side
            try:
                idx = int(side)
                if 0 <= idx < len(names):
                    label = names[idx]
            except (TypeError, ValueError):
                pass
            bits.append(f'{label}: {float(rate) * 100:.1f}%')
        lines.append('Доля промахов по сторонам: ' + ', '.join(bits))
    overkill = agg.get('overkill') or 0
    unreachable = agg.get('unreachable') or 0
    no_attack = agg.get('no_attack_turns') or 0
    limited = agg.get('movement_limited') or 0
    if monte:
        lines.append(f'Урон, потерянный на добивании (оверкилл), {prefix}{float(overkill):.2f}')
        lines.append(f'Не смог достать цель / нет целей, {prefix}{float(unreachable):.2f}')
        lines.append(f'Ходов без атаки, {prefix}{float(no_attack):.2f}')
        lines.append(f'Атаки, сорванные нехваткой движения, {prefix}{float(limited):.2f}')
    else:
        lines.append(f'Урон, потерянный на добивании (оверкилл): {int(overkill)}')
        lines.append(f'Не смог достать цель / нет целей: {int(unreachable)}')
        lines.append(f'Ходов без атаки: {int(no_attack)}')
        lines.append(f'Атаки, сорванные нехваткой движения: {int(limited)}')
        if agg.get('manual_turns'):
            lines.append(f"Ручных ходов: {int(agg.get('manual_turns') or 0)}")
    return lines
