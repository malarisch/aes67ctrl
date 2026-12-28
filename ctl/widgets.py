"""The widgets of the pages: the crosspoint matrix, channel strips with meters, and the look of it all."""
import time

from PyQt6.QtCore import QRect, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSlider, QVBoxLayout, QWidget

BG, PANEL, GRID = QColor("#16171a"), QColor("#1e2024"), QColor("#2b2e34")
TEXT, DIM = QColor("#d0d3d8"), QColor("#7c818b")
AMBER, CYAN, RED, GREEN, VIOLET = (QColor("#f2a93b"), QColor("#4fc3d9"), QColor("#e5484d"),
                                   QColor("#46c480"), QColor("#a58bf0"))

STYLE = """
* { font-family: "Inter", "Cantarell", "Noto Sans", sans-serif; font-size: 10pt; color: #d0d3d8; }
QMainWindow, QWidget#central, QWidget#page, QScrollArea, QScrollArea > QWidget > QWidget { background: #16171a; }
QFrame#bar { background: #1e2024; border-bottom: 1px solid #2b2e34; }
QLabel#title { font-size: 13pt; font-weight: 600; }
QLabel#h2 { font-size: 11pt; font-weight: 600; padding-top: 10px; }
QLabel#dim { color: #7c818b; }
QLabel#bad { color: #e5484d; }
QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox { background: #26292e; border: 1px solid #353941; border-radius: 4px; padding: 4px 8px; }
QComboBox { min-width: 15em; }
QComboBox QAbstractItemView { background: #26292e; selection-background-color: #3a3f48; }
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus { border-color: #f2a93b; }
QPushButton { background: #26292e; border: 1px solid #353941; border-radius: 4px; padding: 5px 12px; }
QPushButton:hover { background: #2e3238; }
QPushButton:pressed { background: #3a3f48; }
QPushButton:disabled { color: #5a5f68; }
QTabWidget::pane { border: 0; }
QTabBar::tab { background: transparent; padding: 8px 18px; color: #7c818b; border-bottom: 2px solid transparent; }
QTabBar::tab:selected { color: #d0d3d8; border-bottom: 2px solid #f2a93b; }
QFrame#strip { background: #1e2024; border: 1px solid #2b2e34; border-radius: 6px; }
QFrame#row { background: #1e2024; border: 1px solid #2b2e34; border-radius: 6px; }
QLabel#chan { font-weight: 600; }
QLabel#step { color: #f2a93b; font-family: "JetBrains Mono", "DejaVu Sans Mono", monospace; }
QPushButton#p48, QPushButton#mute { padding: 3px 0; font-size: 8pt; color: #7c818b; }
QPushButton#p48:checked { background: #e5484d; border-color: #e5484d; color: white; font-weight: 600; }
QPushButton#mute:checked { background: #f2a93b; border-color: #f2a93b; color: #16171a; font-weight: 600; }
QSlider::groove:vertical { width: 4px; background: #2b2e34; border-radius: 2px; }
QSlider::sub-page:vertical { background: #2b2e34; border-radius: 2px; }
QSlider::add-page:vertical { background: #f2a93b; border-radius: 2px; }
QSlider::handle:vertical { height: 10px; margin: 0 -7px; background: #d0d3d8; border-radius: 3px; }
QCheckBox::indicator { width: 15px; height: 15px; border: 1px solid #353941; border-radius: 3px; background: #26292e; }
QCheckBox::indicator:checked { background: #f2a93b; border-color: #f2a93b; }
QMenu { background: #26292e; border: 1px solid #353941; padding: 4px; }
QMenu::item { padding: 5px 22px; border-radius: 3px; }
QMenu::item:selected { background: #3a3f48; }
QMenu::separator { height: 1px; background: #353941; margin: 4px 8px; }
QFrame#card { background: #1e2024; border: 1px solid #2b2e34; border-radius: 8px; }
QFrame#card[sel="true"] { border-color: #f2a93b; }
QFrame#card[off="true"] { background: #1a1b1e; }
QFrame#card QComboBox { min-width: 0; padding: 3px 6px; }
QScrollBar:horizontal { height: 10px; background: transparent; }
QScrollBar::handle:horizontal { background: #353941; border-radius: 4px; min-width: 30px; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
QFrame#card QDoubleSpinBox { padding: 3px 6px; font-family: "JetBrains Mono", "DejaVu Sans Mono", monospace; }
QLabel#num { background: #2b2e34; border-radius: 9px; font-size: 8pt; font-weight: 600; }
QLabel#kind { font-weight: 600; }
QLabel#end { color: #7c818b; font-size: 8pt; font-weight: 600; }
QPushButton#on { padding: 2px 0; font-size: 8pt; color: #7c818b; }
QPushButton#on:checked { background: #46c480; border-color: #46c480; color: #16171a; font-weight: 600; }
QPushButton#tool { padding: 2px 0; color: #7c818b; }
QPushButton#tool:hover { color: #d0d3d8; }
QPushButton#seg { padding: 5px 14px; color: #7c818b; }
QPushButton#seg:checked { background: #3a3f48; border-color: #f2a93b; color: #d0d3d8; font-weight: 600; }
QPushButton#chain { padding: 5px 8px; color: #7c818b; }
QPushButton#chain:checked { background: #4fc3d9; border-color: #4fc3d9; color: #16171a; font-weight: 600; }
QPushButton#add { font-size: 16pt; color: #7c818b; background: transparent; border: 1px dashed #454a54; border-radius: 8px; }
QPushButton#add:hover { color: #f2a93b; border-color: #f2a93b; background: #1e2024; }
QPushButton#add::menu-indicator { image: none; }
QPushButton#store[unsaved="true"] { background: #f2a93b; border-color: #f2a93b; color: #16171a; font-weight: 600; }
"""


class Meter(QWidget):
    """Peak meter, -60 .. 0 dBFS, with fallback and a peak hold line."""
    LOW = -60.0

    def __init__(self):
        super().__init__()
        self.setFixedWidth(7)
        self.db = self.hold = None      # None = no signal path to measure
        self.hold_t = 0.0

    def feed(self, db):
        now = time.monotonic()
        if db is None:
            changed = self.db is not None
            self.db = self.hold = None
        else:
            new = max(db, (self.db if self.db is not None else -120.0) - 1.5)   # 30 dB/s at 20 Hz
            changed = self.db is None or abs(new - self.db) > 0.2
            self.db = new
            if self.hold is None or db >= self.hold or now - self.hold_t > 1.5:
                self.hold, self.hold_t = db, now
        if changed:
            self.update()

    def paintEvent(self, _ev):
        p = QPainter(self)
        w, h = self.width(), self.height()
        p.fillRect(0, 0, w, h, QColor("#101113"))
        if self.db is None:
            return
        def y(db):
            return int(h * (1 - (min(max(db, self.LOW), 0) - self.LOW) / -self.LOW))
        for lo, hi, col in ((self.LOW, -18, GREEN), (-18, -3, AMBER), (-3, 0, RED)):
            top = min(self.db, hi)
            if top > lo:
                p.fillRect(0, y(top), w, y(lo) - y(top), col)
        if self.hold is not None and self.hold > self.LOW:
            p.fillRect(0, y(self.hold), w, 1, TEXT)


# ------------------------------------------------------------- routing matrix
class Matrix(QWidget):
    """Crosspoints: one source (column) per destination (row). The columns are
    given as groups by the page; a click is reported, not applied.
    Rows and columns come in sections (D/A, AES50, AES67, ...) that fold with
    a click on their header.

    A section of rows and a group of columns may have a kind, and fits() says
    whether two kinds have crosspoints: as it is here not where both have one
    and they differ (the outputs of a node take stream channels, its TX
    streams take inputs, nothing else). A page may put another rule there."""
    clicked = pyqtSignal(int, object, bool)     # row, column key, toggle
    hover = pyqtSignal(str)

    CELL, GAP, LEFT, HDR, TITLE_MAX = 15, 6, 112, 18, 170

    def __init__(self, closed_rows, closed_cols):
        super().__init__()
        self.dst = []                   # name per destination, None = not connected
        self.hints = None               # longer names for the line that says what is under the pointer
        self.sections = []              # rows: (title, first destination, count, kind)
        self.row_kind = []              # kind per destination
        self.routing = []               # per destination: 0 = off, else source + 1
        self.also = []                  # (destination, routing value): more crosspoints, where a row takes several
        self.value_of = lambda key: None    # column key -> routing value (set by the main window)
        self.groups = []                # {"title", "section", "color", "cols": [(label, key, hint)], "ghost", "kind"}
        self.cols = []                  # visible columns: (x, label, key, hint, color, kind)
        self.col_of = {}                # routing value -> column index
        self.row_pos = []               # y per destination, None = folded away
        self.row_hdrs = []              # (y, title, count)
        self.col_hdrs = []              # (x, width, title, count, color)
        self.closed_rows, self.closed_cols = closed_rows, closed_cols   # titles, kept by the main window
        self.row_db = []                # level next to the row label
        self.marks = {}                 # row -> a word at the left of its label
        self.cur = None                 # (row, col) under the pointer
        self.width_cols = self.height_rows = self.CELL
        self.title_h = 0                # height of the upright group titles
        self.top = self.HDR + 24        # y of the first row: section headers, titles, column numbers
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.CrossCursor)

    def set_rows(self, dst, sections, hints=None):
        self.dst, self.sections, self.hints = dst, sections, hints
        self.routing = [0] * len(dst)
        self.row_db = [None] * len(dst)
        self.row_kind = [None] * len(dst)
        for _title, first, count, kind in sections:
            self.row_kind[first:first + count] = [kind] * count
        self.arrange()

    @staticmethod
    def fits(a, b):                     # the main window puts the rule of the device here (Device.fits)
        return a is None or b is None or a == b

    def set_groups(self, groups):
        self.groups = groups
        self.arrange()

    def fonts(self):
        small = QFont(self.font())
        small.setPointSizeF(7.5)
        bold = QFont(small)
        bold.setBold(True)
        return small, bold

    def section_text(self, title, count, closed):
        return f"▸ {title} ({count})" if closed else f"▾ {title}"

    def arrange(self):
        cell, gap = self.CELL, self.GAP
        fm = QFontMetrics(self.fonts()[1])
        self.row_pos, self.row_hdrs, y = [None] * len(self.dst), [], 0
        for title, first, count, _kind in self.sections:
            self.row_hdrs.append((y, title, count))
            y += self.HDR
            if title not in self.closed_rows:
                for k in range(count):
                    if k and k % 8 == 0:
                        y += gap
                    self.row_pos[first + k] = y
                    y += cell
            y += gap
        self.height_rows = max(y - gap, cell)

        self.cols, self.col_of, self.col_hdrs, x, i = [], {}, [], 0, 0
        while i < len(self.groups):                 # runs of groups of one section
            title = self.groups[i]["section"]
            j = i
            while j < len(self.groups) and self.groups[j]["section"] == title:
                j += 1
            x0, count = x, sum(len(g["cols"]) for g in self.groups[i:j])
            closed = title in self.closed_cols
            for g in self.groups[i:j]:
                g["x"] = None
                if closed:
                    continue
                g["x"], gx = x, x
                for label, key, hint in g["cols"]:
                    if self.value_of(key) is not None:
                        self.col_of[self.value_of(key)] = len(self.cols)
                    self.cols.append((x, label, key, hint, g["color"], g.get("kind")))
                    x += cell
                x += gap
            x = max(x - gap, x0 + fm.horizontalAdvance(self.section_text(title, count, closed)) + 12)
            self.col_hdrs.append((x0, x - x0, title, count, self.groups[i]["color"]))
            x += 2 * gap
            i = j
        self.width_cols = max(x - 2 * gap, cell)
        # group titles stand upright (reading upwards) above their columns
        self.title_h = min(max([fm.horizontalAdvance(g["title"]) for g in self.groups if g["x"] is not None] or [0]) + 6,
                           self.TITLE_MAX)
        self.top = self.HDR + 6 + self.title_h + 21
        self.cur = None
        self.updateGeometry()
        self.setMinimumSize(self.sizeHint())
        self.resize(self.sizeHint())
        self.update()

    def sizeHint(self):
        return QSize(self.LEFT + self.width_cols + 12, self.top + self.height_rows + 12)

    def cell_at(self, pt):
        y, x = pt.y() - self.top, pt.x() - self.LEFT
        row = next((i for i, ry in enumerate(self.row_pos) if ry is not None and ry <= y < ry + self.CELL), None)
        col = next((i for i, c in enumerate(self.cols) if c[0] <= x < c[0] + self.CELL), None)
        if row is None or col is None or not self.fits(self.row_kind[row], self.cols[col][5]):
            return None
        return row, col

    def header_at(self, pt):
        """(closed set, title) of the section header under the pointer, else None."""
        y, x = pt.y() - self.top, pt.x() - self.LEFT
        if pt.y() < self.HDR + 2:
            return next(((self.closed_cols, t) for hx, w, t, _n, _c in self.col_hdrs if hx <= x < hx + w), None)
        return next(((self.closed_rows, t) for hy, t, _n in self.row_hdrs if hy <= y < hy + self.HDR), None)

    def blocks(self):
        """(y, height, kind) of every run of visible rows: up to eight of one section."""
        out = []
        for title, first, count, kind in self.sections:
            if title not in self.closed_rows:
                out += [(self.row_pos[first + k], min(8, count - k) * self.CELL, kind) for k in range(0, count, 8)]
        return out

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.fillRect(self.rect(), BG)
        cell = self.CELL
        small, bold = self.fonts()
        fm = QFontMetrics(bold)
        blocks = self.blocks()

        p.setFont(bold)
        for x, w, title, count, color in self.col_hdrs:         # column sections
            closed = title in self.closed_cols
            p.fillRect(self.LEFT + x, 2, w, self.HDR - 2, PANEL)
            p.setPen(color)
            p.drawText(QRect(self.LEFT + x + 4, 2, w - 6, self.HDR - 2), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                       self.section_text(title, count, closed))
        for g in self.groups:                       # group titles and the cell blocks
            if g["x"] is None:
                continue
            gx, gw = self.LEFT + g["x"], len(g["cols"]) * cell
            p.setFont(bold)
            p.setPen(g["color"])
            p.save()
            p.translate(gx + gw // 2, self.top - 23)
            p.rotate(-90)
            p.drawText(QRect(0, -8, self.title_h, 16), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                       fm.elidedText(g["title"], Qt.TextElideMode.ElideRight, self.title_h))
            p.restore()
            for by, bh, kind in blocks:
                if not self.fits(kind, g.get("kind")):
                    continue
                y = self.top + by
                p.fillRect(gx, y, gw, bh, QColor("#191b1e") if g.get("ghost") else PANEL)
                p.setPen(QPen(GRID, 1))
                for k in range(len(g["cols"]) + 1):
                    p.drawLine(gx + k * cell, y, gx + k * cell, y + bh)
                for k in range(bh // cell + 1):
                    p.drawLine(gx, y + k * cell, gx + gw, y + k * cell)
        p.setFont(small)
        for i, (x, label, _key, _hint, _color, _kind) in enumerate(self.cols):
            p.setPen(TEXT if self.cur and self.cur[1] == i else DIM)
            p.drawText(QRect(self.LEFT + x, self.top - 18, cell, 16), Qt.AlignmentFlag.AlignCenter, label)

        p.setFont(bold)
        for hy, title, count in self.row_hdrs:      # row sections
            closed, y = title in self.closed_rows, self.top + hy
            p.fillRect(0, y, self.LEFT + self.width_cols, self.HDR - 3, PANEL)
            p.setPen(TEXT)
            p.drawText(QRect(6, y, self.LEFT + self.width_cols - 8, self.HDR - 3),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                       self.section_text(title, count, closed))
        p.setFont(small)
        for row, y in enumerate(self.row_pos):      # row labels and levels
            if y is None:
                continue
            y += self.top
            p.setPen(TEXT if self.cur and self.cur[0] == row else DIM)
            p.drawText(QRect(4, y, self.LEFT - 10, cell),
                       Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, self.dst[row])
            if row in self.marks:
                p.setPen(DIM)
                p.drawText(QRect(6, y, 44, cell), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self.marks[row])
            db = self.row_db[row]
            if db is not None:
                p.fillRect(6, y + 5, 40, 5, QColor("#101113"))
                w = int(40 * (min(max(db, -60.0), 0.0) + 60) / 60)
                p.fillRect(6, y + 5, w, 5, RED if db > -3 else AMBER if db > -18 else GREEN)

        if self.cur:
            r, c = self.cur
            band = QColor(255, 255, 255, 14)
            p.fillRect(self.LEFT, self.top + self.row_pos[r], self.width_cols, cell, band)
            for by, bh, kind in blocks:
                if self.fits(kind, self.cols[c][5]):
                    p.fillRect(self.LEFT + self.cols[c][0], self.top + by, cell, bh, band)

        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        for row, src in list(enumerate(self.routing)) + self.also:
            c = self.col_of.get(src)
            if c is None or self.row_pos[row] is None:
                continue
            p.setBrush(self.cols[c][4])
            p.drawRoundedRect(self.LEFT + self.cols[c][0] + 3, self.top + self.row_pos[row] + 3,
                              cell - 5, cell - 5, 2.5, 2.5)
        p.end()

    def mousePressEvent(self, ev):
        if ev.button() != Qt.MouseButton.LeftButton:
            return
        hdr = self.header_at(ev.position().toPoint())
        if hdr:
            hdr[0].symmetric_difference_update({hdr[1]})    # fold / unfold
            self.arrange()
            return
        cell = self.cell_at(ev.position().toPoint())
        if cell:
            self.clicked.emit(cell[0], self.cols[cell[1]][2], True)

    def mouseMoveEvent(self, ev):
        pt = ev.position().toPoint()
        cell = self.cell_at(pt)
        self.setCursor(Qt.CursorShape.PointingHandCursor if self.header_at(pt) else Qt.CursorShape.CrossCursor)
        if cell != self.cur:
            self.cur = cell
            if cell and ev.buttons() & Qt.MouseButton.LeftButton and self.cols[cell[1]][2][0] != "sap":
                self.clicked.emit(cell[0], self.cols[cell[1]][2], False)
            self.hover.emit(f"{self.cols[cell[1]][3]}  →  {(self.hints or self.dst)[cell[0]]}" if cell else "")
            self.update()

    def leaveEvent(self, _ev):
        self.cur = None
        self.hover.emit("")
        self.update()


class MatrixPane(QWidget):
    """A page around a Matrix, the same for one device and for the whole network: the line that says what is
    under the pointer, with room for the tools of the page at its right (`tools`), the matrix, which scrolls,
    and the legend under it. show() brings the matrix up to date."""

    def __init__(self, closed_rows, closed_cols, legend):
        super().__init__()
        self.setObjectName("page")
        self.row_sig = self.col_sig = None
        v = QVBoxLayout(self)
        v.setContentsMargins(16, 10, 16, 12)
        self.tools = QHBoxLayout()
        self.hint = QLabel("")
        self.hint.setMinimumWidth(320)
        self.tools.addWidget(self.hint)
        self.tools.addStretch(1)
        v.addLayout(self.tools)
        self.matrix = Matrix(closed_rows, closed_cols)
        self.matrix.hover.connect(self.hint.setText)
        v.addWidget(scrolled(self.matrix, resizable=False), 1)
        v.addWidget(label(f"{legend}  ·  click sets or clears, drag sets a run  ·  ▾ / ▸ on a header folds the block", "dim"))

    def show_state(self, rows, groups, routing, also=(), marks=None):
        """rows: what Matrix.set_rows() takes, groups: the columns; they are only set anew when they are
        other ones (that folds nothing, but the pointer loses its cell). routing, also, marks: the crosspoints."""
        m = self.matrix
        if rows != self.row_sig:
            self.row_sig = rows
            m.set_rows(*rows)
        sig = repr([(g["title"], g["section"], g["cols"], g["color"].name(), g.get("ghost"), g.get("kind")) for g in groups])
        if sig != self.col_sig:
            self.col_sig = sig
            m.set_groups(groups)
        state = (list(routing), list(also), marks or {})
        if state != (m.routing, m.also, m.marks):
            m.routing, m.also, m.marks = state
            m.update()


# ------------------------------------------------------- preamps, card channels
class Strip(QFrame):
    """One channel: a slider (gain step or dB), with a meter, a 48 V and a mute button where the channel has them."""
    gain_changed = pyqtSignal(int, int)
    phantom_changed = pyqtSignal(int, bool)
    mute_changed = pyqtSignal(int, bool)

    def __init__(self, ch, lo, hi, unit="", phantom=True, mute=False, meter=True):
        super().__init__()
        self.ch, self.unit = ch, unit
        self.setObjectName("strip")
        self.setFixedWidth(58)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 8, 6, 8)
        lay.setSpacing(6)
        num = QLabel(str(ch + 1))
        num.setObjectName("chan")
        self.step = QLabel(f"{lo}{unit}")
        self.step.setObjectName("step")
        self.slider = QSlider(Qt.Orientation.Vertical)
        self.slider.setRange(lo, hi)
        self.slider.setPageStep(1)
        self.slider.setMinimumHeight(170)
        self.slider.valueChanged.connect(self._gain)
        self.meter = Meter() if meter else None
        mid = QHBoxLayout()
        mid.setSpacing(8)
        mid.addStretch(1)
        mid.addWidget(self.slider)
        if meter:
            mid.addWidget(self.meter)
        mid.addStretch(1)
        lay.addWidget(num, 0, Qt.AlignmentFlag.AlignHCenter)
        lay.addLayout(mid, 1)
        lay.addWidget(self.step, 0, Qt.AlignmentFlag.AlignHCenter)
        self.p48 = self._button("48 V", "p48", self.phantom_changed) if phantom else None
        self.mute = self._button("mute", "mute", self.mute_changed) if mute else None

    def _button(self, text, name, signal):
        b = QPushButton(text)
        b.setObjectName(name)
        b.setCheckable(True)
        b.toggled.connect(lambda on: signal.emit(self.ch, on))
        self.layout().addWidget(b)
        return b

    def _gain(self, v):
        self.step.setText(f"{v}{self.unit}")
        self.gain_changed.emit(self.ch, v)

    def show_values(self, gain, phantom=False, mute=False, span=None):       # from the device: no signals
        self.slider.blockSignals(True)
        if span:
            self.slider.setRange(*span)
        self.slider.setValue(gain)
        self.slider.blockSignals(False)
        for w, on in ((self.p48, phantom), (self.mute, mute)):
            if w:
                w.blockSignals(True)
                w.setChecked(on)
                w.blockSignals(False)
        self.step.setText(f"{gain}{self.unit}")


def clear_layout(lay):
    while lay.count():
        item = lay.takeAt(0)
        if item.widget():
            item.widget().deleteLater()
        elif item.layout():
            clear_layout(item.layout())


def label(text, name=""):
    w = QLabel(text)
    if name:
        w.setObjectName(name)
    return w


def page_widget():
    w = QWidget()
    w.setObjectName("page")
    return w


def scrolled(widget, resizable=True):
    """A page that scrolls when the window is too small for it."""
    scroll = QScrollArea()
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setWidgetResizable(resizable)
    scroll.setWidget(widget)
    if not resizable:
        scroll.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
    return scroll
