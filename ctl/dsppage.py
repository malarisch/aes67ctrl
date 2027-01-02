"""The page for the signal processing of a node (dsp.py): the strips, the frequency response of the chain of
one of them with a handle per filter, and the chain as a row of cards in the order of the signal."""
import math
import re
import wave

from PyQt6.QtCore import QPointF, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (QComboBox, QDoubleSpinBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QMenu,
                             QMessageBox, QPushButton, QVBoxLayout, QWidget)

from .dsp import CLASSIC, DELAY, DYN, FIR, GAIN, KINDS, MUTE, PARAM, POLARITY, SLOPES, level, response, title
from .widgets import AMBER, BG, CYAN, DIM, GREEN, GRID, RED, TEXT, VIOLET, clear_layout, label, page_widget, scrolled

F_LO, F_HI, DB_TOP = 20.0, 20000.0, 27.0
FREQS = [F_LO * (F_HI / F_LO) ** (i / 239) for i in range(240)]
KIND_OF = {CLASSIC: ("passband", ["High pass", "Low pass"]), PARAM: ("shape", ["Bell", "Low shelf", "High shelf"]),
           DYN: ("function", ["Compressor", "Limiter"])}
COLOR = {CLASSIC: CYAN, PARAM: AMBER, DYN: VIOLET, FIR: GREEN}


def hz(f):
    return f"{f / 1000:.2f} kHz" if f >= 1000 else f"{f:.0f} Hz"


# ------------------------------------------------------------------ small widgets
class Value(QDoubleSpinBox):
    """A number of an element. A frequency steps by semitones."""

    def __init__(self, suffix, decimals=1, log=False, step=1.0):
        super().__init__()
        self.log = log
        self.setSuffix(suffix)
        self.setDecimals(decimals)
        self.setSingleStep(step)
        self.setKeyboardTracking(False)
        self.setButtonSymbols(QDoubleSpinBox.ButtonSymbols.NoButtons)
        self.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.setRange(-1e6, 1e6)

    def sizeHint(self):                             # not as wide as the largest number of the range
        return QSize(74, super().sizeHint().height())

    minimumSizeHint = sizeHint

    def stepBy(self, steps):
        if self.log:
            self.setValue(self.value() * 2 ** (steps / 12))
        else:
            super().stepBy(steps)

    def show_value(self, value, span):              # from the device: no signal
        if value is None or self.hasFocus():
            return
        self.blockSignals(True)
        if span:
            self.setRange(*span)
        self.setValue(value)
        self.blockSignals(False)


class Gauge(QWidget):
    """How much of the CPU budget of the audio engine the chains have booked, and what they take in fact."""

    def __init__(self):
        super().__init__()
        self.setFixedSize(150, 14)
        self.booked = self.load = 0.0

    def feed(self, booked, load):
        if (booked, load) != (self.booked, self.load):
            self.booked, self.load = booked, load
            self.update()

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#101113"))
        p.drawRoundedRect(0, 2, w, h - 4, 3, 3)
        p.setBrush(RED if self.booked > 90 else AMBER)
        p.drawRoundedRect(QRectF(0, 2, w * min(self.booked, 100) / 100, h - 4), 3, 3)
        p.setBrush(TEXT)
        p.drawRect(QRectF(w * min(self.load, 100) / 100 - 1, 0, 2, h))


class Curve(QWidget):
    """Output over input level of a compressor or limiter, -60 .. 0 dB."""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(56)
        self.threshold, self.ratio = 0.0, 1.0

    def feed(self, threshold, ratio):
        if (threshold, ratio) != (self.threshold, self.ratio):
            self.threshold, self.ratio = threshold, ratio
            self.update()

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width() - 1, self.height() - 1
        p.fillRect(self.rect(), QColor("#17181b"))
        p.setPen(QPen(GRID, 1))
        for k in range(1, 3):
            p.drawLine(w * k // 3, 0, w * k // 3, h)
            p.drawLine(0, h * k // 3, w, h * k // 3)
        p.drawLine(0, h, w, 0)

        def pt(x, y):
            return QPointF(w * (x + 60) / 60, h * -y / 60)
        t = min(max(self.threshold, -60.0), 0.0)
        p.setPen(QPen(VIOLET, 2))
        p.drawPolyline([pt(-60, -60), pt(t, t), pt(0, t - t / max(self.ratio, 1.0))])
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(VIOLET)
        p.drawEllipse(pt(t, t), 3, 3)


# -------------------------------------------------------------- frequency response
class Response(QWidget):
    """Level over frequency of a chain: of all it does (filled) and of the chosen element (line). Every filter
    has a handle: dragging it changes frequency and gain, the wheel the Q, a double click switches it off."""
    picked = pyqtSignal(int)            # object number of the element under a click
    edited = pyqtSignal()

    def __init__(self, dsp, rate):
        super().__init__()
        self.dsp, self.rate = dsp, rate
        self.chain, self.sel = [], 0
        self.note = ""
        self.cache = {}                 # object number -> (what it was computed from, response)
        self.drag = None
        self.setMinimumHeight(230)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)

    def area(self):
        return QRectF(40, 10, self.width() - 54, self.height() - 34)

    def x(self, f):
        r = self.area()
        return r.left() + r.width() * math.log(min(max(f, F_LO), F_HI) / F_LO) / math.log(F_HI / F_LO)

    def y(self, db):
        r = self.area()
        return r.top() + r.height() * (DB_TOP - min(max(db, -200.0), 200.0)) / (2 * DB_TOP)

    def freq(self, x):
        r = self.area()
        return F_LO * (F_HI / F_LO) ** min(max((x - r.left()) / r.width(), 0.0), 1.0)

    def gain(self, y):
        r = self.area()
        return DB_TOP - (y - r.top()) / r.height() * 2 * DB_TOP

    def of(self, e):
        """Response of an element, computed once per set of values."""
        key = (tuple(sorted(e["v"].items())), id(e["taps"]))
        if self.cache.get(e["ono"], (None,))[0] != key:
            self.cache[e["ono"]] = (key, response(e, FREQS, self.rate))
        return self.cache[e["ono"]][1]

    def handles(self):
        """(element, number in the chain, point) of the filters."""
        out = []
        for i, e in enumerate(self.chain):
            if e["cid"] in (CLASSIC, PARAM) and "freq" in e["v"]:
                out.append((e, i + 1, QPointF(self.x(e["v"]["freq"]), self.y(e["v"].get("gain", 0.0)))))
        return out

    def at(self, pos):
        hit = [(e, pt) for e, _n, pt in self.handles() if (pt - pos).manhattanLength() < 16]
        return min(hit, key=lambda h: (h[1] - pos).manhattanLength() + (0 if h[0]["ono"] == self.sel else 6))[0] if hit else None

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), BG)
        r = self.area()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#1a1c1f"))
        p.drawRoundedRect(r, 6, 6)
        small = QFont(self.font())
        small.setPointSizeF(7.5)
        p.setFont(small)
        for decade in (10, 100, 1000, 10000):
            for m in range(1, 10):
                f = decade * m
                if F_LO <= f <= F_HI:
                    x = self.x(f)
                    p.setPen(QPen(GRID if m == 1 else QColor("#212327"), 1))
                    p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
                    if m in (1, 2, 5):
                        p.setPen(DIM)
                        p.drawText(QRectF(x - 20, r.bottom() + 4, 40, 14), Qt.AlignmentFlag.AlignCenter,
                                   f"{f // 1000}k" if f >= 1000 else str(f))
        for db in range(-24, 25, 6):
            y = self.y(db)
            p.setPen(QPen(QColor("#3a3f48") if db == 0 else GRID if db % 12 == 0 else QColor("#212327"), 1))
            p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
            if db % 12 == 0:
                p.setPen(DIM)
                p.drawText(QRectF(0, y - 7, 34, 14), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"{db:+d}" if db else "0 dB")

        total, any_on = [1.0] * len(FREQS), False
        for e in self.chain:
            h = self.of(e)
            if h and e["on"]:
                total, any_on = [a * b for a, b in zip(total, h)], True
        p.setClipRect(r)
        xs = [self.x(f) for f in FREQS]

        def path(h):
            line = QPainterPath(QPointF(xs[0], self.y(level(h[0]))))
            for x, v in zip(xs[1:], h[1:]):
                line.lineTo(x, self.y(level(v)))
            return line
        line = path(total)
        fill = QPainterPath(line)
        fill.lineTo(xs[-1], self.y(0))
        fill.lineTo(xs[0], self.y(0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(242, 169, 59, 36))
        p.drawPath(fill)
        chosen = next((e for e in self.chain if e["ono"] == self.sel), None)
        if chosen and self.of(chosen) and len(self.chain) > 1:
            p.setPen(QPen(COLOR.get(chosen["cid"], TEXT) if chosen["on"] else DIM, 1.2, Qt.PenStyle.DashLine))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path(self.of(chosen)))
        p.setPen(QPen(AMBER if any_on else DIM, 2))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(line)
        p.setClipping(False)

        bold = QFont(small)
        bold.setBold(True)
        p.setFont(bold)
        for e, n, pt in self.handles():
            color = COLOR[e["cid"]] if e["on"] else DIM
            p.setPen(QPen(TEXT if e["ono"] == self.sel else color, 2 if e["ono"] == self.sel else 1.5))
            p.setBrush(color if e["on"] else QColor("#1a1c1f"))
            p.drawEllipse(pt, 9, 9)
            p.setPen(BG if e["on"] else DIM)
            p.drawText(QRectF(pt.x() - 9, pt.y() - 9, 18, 18), Qt.AlignmentFlag.AlignCenter, str(n))
        p.setFont(small)
        p.setPen(DIM)
        text = self.note
        if chosen and chosen["cid"] in (CLASSIC, PARAM) and "freq" in chosen["v"]:
            v = chosen["v"]
            text = f"{title(chosen)}   {hz(v['freq'])}" + (f"   {v['gain']:+.1f} dB   Q {v['q']:.2f}" if "q" in v and "gain" in v else "")
        elif not self.chain:
            text = text or "nothing in this chain: add what it should do below"
        p.drawText(r.adjusted(10, 6, -10, -6), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop, text)

    def mousePressEvent(self, ev):
        e = self.at(ev.position())
        if e and ev.button() == Qt.MouseButton.LeftButton:
            self.drag = e
            self.picked.emit(e["ono"])

    def mouseMoveEvent(self, ev):
        pos = ev.position()
        if self.drag and ev.buttons() & Qt.MouseButton.LeftButton:
            e = self.drag
            self.dsp.set(e, "freq", round(self.freq(pos.x()), 1))
            if e["cid"] == PARAM:
                self.dsp.set(e, "gain", round(self.gain(pos.y()), 1))
            self.edited.emit()
        else:
            self.setCursor(Qt.CursorShape.SizeAllCursor if self.at(pos) else Qt.CursorShape.ArrowCursor)

    def mouseReleaseEvent(self, _ev):
        self.drag = None

    def mouseDoubleClickEvent(self, ev):
        e = self.at(ev.position())
        if e:
            self.dsp.enable(e, not e["on"])
            self.edited.emit()

    def wheelEvent(self, ev):
        e = self.at(ev.position())
        if e and e["cid"] == PARAM and "q" in e["v"]:
            self.dsp.set(e, "q", round(e["v"]["q"] * 1.12 ** (ev.angleDelta().y() / 120), 2))
            self.picked.emit(e["ono"])
            self.edited.emit()
            ev.accept()
        else:
            ev.ignore()


# ------------------------------------------------------------------------ the page
def read_taps(path):
    """FIR coefficients of a file: numbers as text (one per line, or separated by blanks, commas, semicolons),
    or the first channel of a PCM WAV file."""
    if path.lower().endswith(".wav"):
        with wave.open(path, "rb") as w:
            width, chans, raw = w.getsampwidth(), w.getnchannels(), w.readframes(w.getnframes())
        step = width * chans
        return [int.from_bytes(raw[i:i + width], "little", signed=width > 1) / float(1 << (8 * width - 1)) - (1.0 if width == 1 else 0.0)
                for i in range(0, len(raw) - step + 1, step)]
    with open(path, encoding="utf-8", errors="replace") as f:
        lines = [line.split("#")[0] for line in f]
    return [float(x) for x in re.split(r"[\s,;]+", " ".join(lines)) if x]


class DspPage(QWidget):
    def __init__(self, dsp):
        super().__init__()
        self.setObjectName("page")
        self.dsp, self.link = dsp, dsp.link
        self.strips = sorted(dsp.strips, key=lambda s: (s["side"] not in ("In", "ADC"), s["role"]))     # as the signal runs
        self.cur = self.strips[0] if self.strips else None
        self.sel = 0                    # object number of the chosen element
        self.sig = None                 # what the cards were built from
        self.cards = []                 # (element, frame, show(element))
        v = QVBoxLayout(self)
        v.setContentsMargins(16, 12, 16, 12)
        v.setSpacing(10)

        top = QHBoxLayout()
        top.setSpacing(6)
        self.strip_btn, self.link_btn = {}, {}
        for side in dict.fromkeys(s["side"] for s in self.strips):
            mine = [s for s in self.strips if s["side"] == side]
            if self.strip_btn:
                top.addSpacing(18)
            for i, s in enumerate(mine):
                b = self.strip_btn[s["ono"]] = QPushButton(s["role"])
                b.setObjectName("seg")
                b.setCheckable(True)
                b.clicked.connect(lambda _on, s=s: self.choose(s))
                top.addWidget(b)
                if i == 0 and len(mine) == 2 and side in dsp.groups:
                    k = self.link_btn[side] = QPushButton("link")
                    k.setObjectName("chain")
                    k.setCheckable(True)
                    k.setToolTip("Both run one chain: the one of the strip chosen when linking")
                    k.clicked.connect(lambda on, side=side: self.set_link(side, on))
                    top.addWidget(k)
        top.addStretch(1)
        self.gauge = Gauge()
        self.gauge.setToolTip("CPU budget of the audio engine: booked by the chains (bar) and measured (line)")
        self.usage = label("", "dim")
        self.store = QPushButton("Store")
        self.store.setObjectName("store")
        self.store.setToolTip("Keep the chains over a restart of the device")
        self.store.clicked.connect(self.keep)
        top.addWidget(self.usage)
        top.addWidget(self.gauge)
        top.addSpacing(10)
        top.addWidget(self.store)
        v.addLayout(top)

        self.plot = Response(dsp, self.link.dev.probe.rate if self.link.probe else 48000)
        self.plot.picked.connect(self.select)
        self.plot.edited.connect(self.show_values)
        v.addWidget(self.plot, 1)

        self.head = label("", "dim")
        self.follow = QComboBox()                   # stage box: any strip can run the chain of another one
        self.follow.setToolTip("The strip runs its own chain, or the one of another strip")
        self.follow.activated.connect(self.set_follow)
        self.follow.setVisible(bool(dsp.masters))
        line = QHBoxLayout()
        line.addWidget(self.head, 1)
        line.addWidget(self.follow)
        v.addLayout(line)
        inner = page_widget()
        self.row = QHBoxLayout(inner)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.setSpacing(8)
        area = scrolled(inner)
        area.setFixedHeight(288)
        v.addWidget(area)
        self.link.changed.connect(self.refresh)
        self.refresh()

    # ---- what is shown
    def real(self):
        """The strip whose chain the chosen one runs: itself, or the one it follows."""
        return self.dsp.strip(self.cur["follows"]) or self.cur if self.cur["follows"] else self.cur

    def choose(self, strip):
        self.cur, self.sel = strip, 0
        self.refresh()

    def select(self, ono):
        if ono != self.sel:
            self.sel = ono
            self.mark()
            self.plot.sel = ono
            self.plot.update()

    def mark(self):
        for e, frame, _show in self.cards:
            for name, on in (("sel", e["ono"] == self.sel), ("off", not e["on"])):
                if frame.property(name) != on:
                    frame.setProperty(name, on)
                    frame.style().unpolish(frame)
                    frame.style().polish(frame)

    def refresh(self):
        """The state of the device is another."""
        if not self.cur:
            return
        d, st = self.dsp, self.dsp.status
        for ono, b in self.strip_btn.items():
            b.setChecked(ono == self.cur["ono"])
        for side, b in self.link_btn.items():
            b.setChecked(len(d.linked.get(side, [])) == 2)
        load = 100 * st["load"] / st["load_max"] if st["load_max"] else 0.0
        self.gauge.feed(st["budget"], load)
        self.usage.setText("   ·   ".join([f"FIR filters free: {st['fir_free']} of {st['fir_pool']}"] +
                                          ([f"late blocks: {st['late']}"] if st["late"] else []) +
                                          [f"CPU budget: {st['budget']:.0f} % booked, {load:.0f} % used"]))
        if self.store.property("unsaved") != (not st["stored"]):
            self.store.setProperty("unsaved", not st["stored"])
            self.store.style().unpolish(self.store)
            self.store.style().polish(self.store)
        self.store.setText("Stored" if st["stored"] else "Store")
        self.store.setEnabled(not st["stored"])

        real = self.real()
        chain = real["elems"]
        sig = (real["ono"], self.cur["ono"], [(e["ono"], e["cid"], title(e)) for e in chain], st["fir_free"] > 0)
        if sig != self.sig:
            self.sig = sig
            self.build(real, chain)
        if real is not self.cur:
            self.head.setText(f"{self.cur['role']} is linked: it runs the chain of {real['role']}, shown here")
        elif d.linked.get(self.cur["side"]):
            self.head.setText(f"Chain of {real['role']}, also run by the strip linked to it")
        elif any(s["follows"] == self.cur["ono"] for s in self.strips):
            also = ", ".join(s["role"] for s in self.strips if s["follows"] == self.cur["ono"])
            self.head.setText(f"Chain of {real['role']}, also run by {also}")
        else:
            self.head.setText(f"Chain of {real['role']}")
        if d.masters:           # what the chosen strip can follow: a strip that follows none itself; none while it is followed
            led = any(s["follows"] == self.cur["ono"] for s in self.strips)
            items = [("own chain", None)] + [(f"chain of {s['role']}", s["ono"]) for s in self.strips
                                             if s is not self.cur and not s["follows"] and not led]
            if [self.follow.itemText(i) for i in range(self.follow.count())] != [t for t, _ono in items]:
                self.follow.clear()
                for text, ono in items:
                    self.follow.addItem(text, ono)
            self.follow.setCurrentIndex(max(self.follow.findData(self.cur["follows"]), 0))
        self.plot.chain, self.plot.sel = chain, self.sel
        self.show_values()

    def show_values(self):
        for e, _frame, show in self.cards:
            show(e)
        self.mark()
        self.plot.update()

    # ---- the cards
    def build(self, strip, chain):
        clear_layout(self.row)
        self.cards = []
        if self.sel not in [e["ono"] for e in chain]:
            self.sel = 0
        self.row.addWidget(label("IN  ▸", "end"), 0, Qt.AlignmentFlag.AlignVCenter)
        for i, e in enumerate(chain):
            self.row.addWidget(self.card(strip, e, i, len(chain)))
        add = QPushButton("+")
        add.setObjectName("add")
        add.setFixedSize(56, 262)
        add.setToolTip("Add to the end of the chain")
        menu = QMenu(add)
        for kind in KINDS:
            if kind is None:
                menu.addSeparator()
                continue
            name, cid, first = kind
            act = menu.addAction(name)
            act.setEnabled(cid != FIR or self.dsp.status["fir_free"] > 0)
            act.triggered.connect(lambda _on, cid=cid, first=first: self.dsp.add(strip, cid, first))
        add.setMenu(menu)
        self.add_menu = menu
        self.row.addWidget(add)
        self.row.addWidget(label("▸  OUT", "end"), 0, Qt.AlignmentFlag.AlignVCenter)
        self.row.addStretch(1)

    def card(self, strip, e, i, count):
        d, cid = self.dsp, e["cid"]
        frame = QFrame()
        frame.setObjectName("card")
        frame.setFixedSize(190, 262)
        frame.mousePressEvent = lambda _ev: self.select(e["ono"])
        v = QVBoxLayout(frame)
        v.setContentsMargins(10, 10, 10, 8)
        v.setSpacing(6)
        shows = []                      # show(element) per widget

        head = QHBoxLayout()
        head.setSpacing(6)
        num = label(str(i + 1), "num")
        num.setFixedSize(18, 18)
        num.setAlignment(Qt.AlignmentFlag.AlignCenter)
        head.addWidget(num)
        if cid in KIND_OF:              # what it is can be changed
            prop, names = KIND_OF[cid]
            kind = QComboBox()
            kind.addItems(names)
            kind.activated.connect(lambda k: (d.set(e, prop, k + 1), self.select(e["ono"]), self.refresh()))
            shows.append(lambda e, w=kind, prop=prop: w.view().isVisible() or w.setCurrentIndex(e["v"].get(prop, 1) - 1))
            head.addWidget(kind, 1)
        else:
            head.addWidget(label(title(e), "kind"), 1)
        on = QPushButton("on")
        on.setObjectName("on")
        on.setCheckable(True)
        on.setFixedWidth(34)
        on.setToolTip("Off: the signal passes this element unchanged")
        on.clicked.connect(lambda state: (d.enable(e, state), self.show_values()))
        shows.append(lambda e, w=on: (w.setChecked(e["on"]), w.setText("on" if e["on"] else "off")))
        head.addWidget(on)
        v.addLayout(head)

        form = QGridLayout()
        form.setHorizontalSpacing(8)
        form.setVerticalSpacing(5)
        form.setColumnStretch(1, 1)

        def number(text, name, suffix, decimals=1, log=False, step=1.0):
            w = Value(suffix, decimals, log, step)
            w.valueChanged.connect(lambda x: (d.set(e, name, x), self.select(e["ono"]), self.show_values()))
            shows.append(lambda e, w=w: w.show_value(e["v"].get(name), e["span"].get(name)))
            form.addWidget(label(text, "dim"), form.rowCount(), 0)
            form.addWidget(w, form.rowCount() - 1, 1)
            return w

        def switch(text, name, on_value, off_value):
            b = QPushButton(text)
            b.setObjectName("mute")
            b.setCheckable(True)
            b.setMinimumHeight(34)
            b.clicked.connect(lambda state: (d.set(e, name, on_value if state else off_value), self.show_values()))
            shows.append(lambda e, b=b: b.setChecked(e["v"].get(name) == on_value))
            v.addWidget(b)

        limiter = cid == DYN and e["v"].get("function") == 2
        if cid == GAIN:
            number("Gain", "gain", " dB", 1, step=0.5)
        elif cid == MUTE:
            switch("MUTE", "state", 1, 2)
        elif cid == POLARITY:
            switch("Ø  INVERT", "state", 2, 1)
        elif cid == DELAY:
            number("Delay", "time", " ms", 2, step=0.1)
            way = label("", "dim")
            shows.append(lambda e: way.setText(f"sound travels {e['v'].get('time', 0) * 0.343:.2f} m in that time"))
            way.setWordWrap(True)
            form.addWidget(way, form.rowCount(), 0, 1, 2)
        elif cid == CLASSIC:
            number("Freq", "freq", " Hz", 0, log=True)
            slope = QComboBox()
            slope.addItems([name for name, _shape, _order in SLOPES])
            slope.activated.connect(lambda k: (d.set(e, "shape", SLOPES[k][1], clamp=False),
                                               d.set(e, "order", SLOPES[k][2], clamp=False), self.show_values()))
            shows.append(lambda e: slope.view().isVisible() or slope.setCurrentIndex(
                next((k for k, s in enumerate(SLOPES) if s[1:] == (e["v"].get("shape"), e["v"].get("order"))), -1)))
            form.addWidget(slope, form.rowCount(), 0, 1, 2)
        elif cid == PARAM:
            number("Freq", "freq", " Hz", 0, log=True)
            number("Gain", "gain", " dB", 1, step=0.5)
            number("Q", "q", "", 2, step=0.1)
        elif cid == DYN:
            curve = Curve()
            shows.append(lambda e: curve.feed(e["v"].get("threshold", 0.0), 1000.0 if limiter else e["v"].get("ratio", 1.0)))
            v.addWidget(curve)
            number("Thresh", "threshold", " dB", 1, step=0.5)
            if not limiter:
                number("Ratio", "ratio", " : 1", 1, step=0.5)
                number("Attack", "attack", " ms", 1)
            number("Release", "release", " ms", 0, step=10)
        elif cid == FIR:
            taps = label("", "dim")
            taps.setWordWrap(True)
            shows.append(lambda e: taps.setText(
                f"{len(e['taps'])} of up to {e['most']} coefficients" if e["taps"] else
                f"no coefficients: the signal passes. Up to {e['most']} at {self.plot.rate} Hz."))
            v.addWidget(taps)
            load = QPushButton("Load file …")
            load.setToolTip("Coefficients as text (one number per line) or a PCM WAV file with the impulse response")
            load.clicked.connect(lambda: self.load_fir(e))
            clear = QPushButton("Clear")
            clear.clicked.connect(lambda: (d.load_fir(e, []), self.show_values()))
            v.addWidget(load)
            v.addWidget(clear)
        v.addLayout(form)
        v.addStretch(1)

        foot = QHBoxLayout()
        foot.setSpacing(4)
        for text, tip, to in (("◀", "Earlier in the chain", i - 1), ("▶", "Later in the chain", i + 1)):
            b = QPushButton(text)
            b.setObjectName("tool")
            b.setFixedWidth(30)
            b.setToolTip(tip)
            b.setEnabled(0 <= to < count)
            b.clicked.connect(lambda _on, to=to: (d.move(strip, e, to), self.select(e["ono"]), self.refresh()))
            foot.addWidget(b)
        foot.addStretch(1)
        rm = QPushButton("✕")
        rm.setObjectName("tool")
        rm.setFixedWidth(30)
        rm.setToolTip("Remove from the chain")
        rm.clicked.connect(lambda: (d.remove(strip, e), self.refresh()))
        foot.addWidget(rm)
        v.addLayout(foot)
        self.cards.append((e, frame, lambda e: [show(e) for show in shows]))
        return frame

    # ---- page -> device
    def set_follow(self, index):
        master = self.follow.itemData(index)
        if master and self.cur["elems"] and QMessageBox.question(
                self, "Link", f"{self.cur['role']} will run the chain of {self.dsp.strip(master)['role']}. Its own "
                f"chain ({len(self.cur['elems'])} elements) is lost. Link them?") != QMessageBox.StandardButton.Yes:
            return self.refresh()
        self.dsp.follow(self.cur, master)
        self.refresh()

    def set_link(self, side, on):
        d = self.dsp
        mine = [s for s in self.strips if s["side"] == side]
        master = self.cur if self.cur in mine else mine[0]
        lost = [s for s in mine if s is not master and s["elems"]]
        if on and lost and QMessageBox.question(
                self, "Link", f"{lost[0]['role']} will run the chain of {master['role']}. Its own chain "
                f"({len(lost[0]['elems'])} elements) is lost. Link them?") != QMessageBox.StandardButton.Yes:
            return self.refresh()
        d.link_side(side, master["ono"] if on else None)
        self.refresh()

    def load_fir(self, e):
        path, _filter = QFileDialog.getOpenFileName(self, "FIR coefficients", "", "Coefficients (*.txt *.csv *.dat *.fir *.wav);;All files (*)")
        if not path:
            return
        try:
            taps = read_taps(path)
        except (OSError, ValueError, wave.Error, EOFError) as err:
            return self.link.say(f"cannot read the coefficients: {err}")
        if not taps:
            return self.link.say("the file has no coefficients")
        if e["most"] and len(taps) > e["most"]:
            self.link.say(f"the file has {len(taps)} coefficients: only the first {e['most']} are used")
            taps = taps[:e["most"]]
        self.dsp.load_fir(e, taps)
        self.show_values()

    def keep(self):
        self.dsp.store()
        self.refresh()
