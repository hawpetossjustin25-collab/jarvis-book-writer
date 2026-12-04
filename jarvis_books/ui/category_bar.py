"""The row of category buttons above the window's pages. Qt's own tab bar keeps every tab on one line and hides
the ones that don't fit, so this bar wraps the categories onto as many rows as the window's width needs. It
drives the window's QTabWidget (whose own bar is hidden), so everything that switches tabs keeps working."""
from __future__ import annotations

from PyQt6.QtCore import QPoint, QRect, QSize, Qt
from PyQt6.QtWidgets import QButtonGroup, QLayout, QPushButton, QSizePolicy, QTabWidget, QWidget


class FlowLayout(QLayout):
    """Lays items left to right and starts a new row when the next one doesn't fit, using at least `min_rows`
    rows (as even as it can) however wide the window is."""

    def __init__(self, parent=None, spacing: int = 4, min_rows: int = 1):
        super().__init__(parent)
        self._items = []
        self._spacing = spacing
        self.min_rows = max(1, min_rows)
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._arrange(QRect(0, 0, width, 0), move=False)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._arrange(rect, move=True)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        return size + QSize(m.left() + m.right(), m.top() + m.bottom())

    def _arrange(self, rect: QRect, move: bool) -> int:
        m = self.contentsMargins()
        area = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x, y, row_h, in_row = area.x(), area.y(), 0, 0
        shown = [i for i in self._items if i.widget() is None or not i.widget().isHidden()]
        per_row = -(-len(shown) // self.min_rows) if shown else 1
        for item in shown:
            hint = item.sizeHint()
            if in_row and (x + hint.width() > area.right() + 1 or in_row >= per_row):
                x, y, row_h, in_row = area.x(), y + row_h + self._spacing, 0, 0
            in_row += 1
            if move:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x += hint.width() + self._spacing
            row_h = max(row_h, hint.height())
        return y + row_h - rect.y() + m.bottom()


class CategoryBar(QWidget):
    """One checkable button per page of `tabs`, on two rows or more when the window is narrow; clicking one shows
    that page."""

    def __init__(self, tabs: QTabWidget, parent=None, min_rows: int = 2):
        super().__init__(parent)
        self.setObjectName("categoryBar")
        self.tabs = tabs
        self.flow = FlowLayout(self, min_rows=min_rows)
        self.flow.setContentsMargins(6, 6, 6, 4)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.group.idClicked.connect(self.tabs.setCurrentIndex)
        self.buttons: list[QPushButton] = []
        sp = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        sp.setHeightForWidth(True)
        self.setSizePolicy(sp)
        tabs.currentChanged.connect(self._show_current)
        tabs.tabBar().hide()
        self.sync()

    def sync(self) -> None:
        """Buttons for every page, in the tabs' order (call again after adding a page)."""
        for b in self.buttons:
            self.group.removeButton(b)
            self.flow.removeWidget(b)
            b.deleteLater()
        self.buttons = []
        for i in range(self.tabs.count()):
            b = QPushButton(self.tabs.tabText(i))
            b.setObjectName("category")
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setToolTip(f"Open {self.tabs.tabText(i)}")
            self.group.addButton(b, i)
            self.flow.addWidget(b)
            self.buttons.append(b)
        self._show_current(self.tabs.currentIndex())
        self.updateGeometry()

    def _show_current(self, index: int) -> None:
        if 0 <= index < len(self.buttons):
            self.buttons[index].setChecked(True)

    def rows(self) -> int:
        """How many rows the buttons take at the bar's current width."""
        return len({b.y() for b in self.buttons if b.isVisible()})

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self.flow.heightForWidth(width)

    def sizeHint(self) -> QSize:
        width = max(self.width(), 200)
        return QSize(width, self.flow.heightForWidth(width))
