import pytest
from PySide6.QtCore import QEvent, QPointF, QRectF, Qt
from PySide6.QtGui import QMouseEvent, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import QApplication, QStyleOptionViewItem, QTableView, QWidget
from pytestqt.qtbot import QtBot

from chess_trainer.ui.charts import (
    BAR_MAX_WIDTH,
    SECOND_STEPS,
    SPARKLINE_ROLE,
    SPARKLINE_WIDTH,
    Bar,
    BarChart,
    SparklineDelegate,
    nice_ticks,
    sparkline_points,
)


def press(widget: QWidget, pos: QPointF) -> None:
    left = Qt.MouseButton.LeftButton
    event = QMouseEvent(
        QEvent.Type.MouseButtonPress,
        pos,
        widget.mapToGlobal(pos),
        left,
        left,
        Qt.KeyboardModifier(0),
    )
    QApplication.sendEvent(widget, event)


@pytest.mark.parametrize(
    ("maximum", "ticks"),
    [
        (0, [0, 1]),
        (-5, [0, 1]),
        (100, [0, 25, 50, 75, 100]),
        (7, [0, 2, 4, 6, 8]),
        (42.5, [0, 20, 40, 60]),
        (1, [0, 0.25, 0.5, 0.75, 1]),
        (1300, [0, 500, 1000, 1500]),
    ],
)
def test_nice_ticks(maximum: float, ticks: list[float]) -> None:
    assert nice_ticks(maximum) == pytest.approx(ticks)


def test_nice_ticks_cover_the_maximum() -> None:
    for maximum in (0.3, 3, 9.99, 12, 61, 777, 86_400):
        ticks = nice_ticks(maximum)
        assert ticks[0] == 0 and ticks[-1] >= maximum
        assert 3 <= len(ticks) - 1 <= 8


@pytest.fixture
def chart(qtbot: QtBot) -> BarChart:
    chart = BarChart()
    qtbot.addWidget(chart)
    chart.resize(400, 200)
    chart.set_bars([Bar("C1", 30), Bar("C2", 20), Bar("C3", 10, "third")], highlight=1)
    chart.show()
    return chart


def test_bars_are_scaled_to_the_top_tick(chart: BarChart) -> None:
    plot = chart.plot_rect()
    first, second, third = (chart.bar_rect(i) for i in range(3))
    assert first.height() == pytest.approx(plot.height())  # 30 is the top tick
    assert second.height() == pytest.approx(plot.height() * 2 / 3)
    assert first.bottom() == pytest.approx(plot.bottom()) == third.bottom()
    assert first.width() <= BAR_MAX_WIDTH
    assert first.left() < second.left() < third.left()


def test_bar_at_and_click(qtbot: QtBot, chart: BarChart) -> None:
    centres = [chart.bar_rect(i).center() for i in range(3)]
    assert [chart.bar_at(c) for c in centres] == [0, 1, 2]
    plot = chart.plot_rect()
    assert chart.bar_at(QPointF(plot.left() - 1, plot.center().y())) is None
    assert chart.bar_at(QPointF(plot.center().x(), plot.bottom() + 5)) is None
    with qtbot.waitSignal(chart.bar_clicked) as blocker:
        press(chart, centres[2])
    assert blocker.args == [2]


def test_highlight_and_empty(qtbot: QtBot, chart: BarChart) -> None:
    assert chart.highlight() == 1
    chart.set_highlight(7)
    assert chart.highlight() is None
    chart.set_bars([])
    assert chart.bar_at(QPointF(100, 100)) is None
    chart.set_empty_text("Nothing here")
    chart.grab()  # paints the empty state


def test_paints_many_bars(qtbot: QtBot, chart: BarChart) -> None:
    chart.set_bars([Bar(f"{d} Oct", d % 7) for d in range(1, 60)], format_value=str)
    image = chart.grab().toImage()
    assert not image.isNull()


def test_markers_and_labels_on_every_column(qtbot: QtBot, chart: BarChart) -> None:
    chart.set_bars(
        [Bar("a", 50, marker=100), Bar("b", 20), Bar("c", 0, marker=0, cap="—")],
        format_value=lambda value: f"{value:.0f}%",
        label_all=True,
    )
    plot = chart.plot_rect()
    assert chart.marker_y(0) == pytest.approx(plot.top())  # the marker sets the top tick
    assert chart.bar_rect(0).height() == pytest.approx(plot.height() / 2)
    assert chart.marker_y(1) is None
    assert chart.marker_y(2) == pytest.approx(plot.bottom())
    assert not chart.grab().toImage().isNull()


def test_sparkline_points() -> None:
    rect = QRectF(0, 0, 60, 20)
    assert sparkline_points([], rect) == []
    [single] = sparkline_points([5], rect)
    assert (single.x(), single.y()) == (30, 10)
    points = sparkline_points([10, 30, 20], rect)
    assert [(p.x(), p.y()) for p in points] == [(0, 20), (30, 0), (60, 10)]
    flat = sparkline_points([4, 4], rect)
    assert [p.y() for p in flat] == [10, 10]


def test_sparkline_delegate_paints(qtbot: QtBot) -> None:
    model = QStandardItemModel(3, 1)
    for row, values in enumerate(([3, 2, 1], [1, 2], [])):
        item = QStandardItem("text")
        item.setData(values, SPARKLINE_ROLE)
        model.setItem(row, 0, item)
    view = QTableView()
    qtbot.addWidget(view)
    view.setModel(model)
    delegate = SparklineDelegate(view)
    view.setItemDelegateForColumn(0, delegate)
    view.selectRow(0)
    view.show()
    assert not view.grab().isNull()
    option = QStyleOptionViewItem()
    option.initFrom(view)
    assert delegate.sizeHint(option, model.index(0, 0)).width() > SPARKLINE_WIDTH


def test_nice_ticks_with_steps() -> None:
    assert nice_ticks(100, steps=SECOND_STEPS) == [0, 30, 60, 90, 120]
    assert nice_ticks(41, steps=SECOND_STEPS) == [0, 15, 30, 45]
    assert nice_ticks(0, steps=SECOND_STEPS) == [0, 1]
    assert nice_ticks(50_000, steps=(1, 2)) == [0, 20_000, 40_000, 60_000]  # beyond the steps
