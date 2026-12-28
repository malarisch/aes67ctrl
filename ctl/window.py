"""The window: the page of the whole network, and the pages of the one device chosen in the list at the right."""
import re
import sys
import time

from PyQt6.QtCore import QSettings, Qt, QTimer
from PyQt6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
                             QListWidget, QListWidgetItem, QMainWindow, QPushButton, QSpinBox, QStyledItemDelegate, QTabWidget,
                             QVBoxLayout, QWidget)

from .devices import OFF, ONO_DEVMGR, STREAM_CHANNELS, numbers
from .link import Link
from .net import RTP_PORT, Browser, Levels, Sap, local_ip, to_db
from .network import Network, NetworkPage
from .oca import BASIC, level
from .widgets import AMBER, DIM, GREEN, RED, STYLE, MatrixPane, clear_layout, label, page_widget, scrolled


def spaced(role):
    """Role of an object as a label: "PathDelayNs" -> "Path Delay Ns", "IPAddress" -> "IP Address"."""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", role)


def dot(color):
    """The mark of a state in the list of devices."""
    pix = QPixmap(12, 12)
    pix.fill(QColor(0, 0, 0, 0))
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(color)
    p.drawEllipse(2, 2, 8, 8)
    p.end()
    return QIcon(pix)


def mbit(bits):
    return f"{bits / 1e6:.1f} Mbit/s"


class DeviceItem(QStyledItemDelegate):
    """An entry of the list of devices: what the item is, and at its right, one over the other, the two short
    texts of its role FIGURES (temperature; traffic sent ↑ and received ↓)."""
    FIGURES = Qt.ItemDataRole.UserRole + 1

    def paint(self, p, option, index):
        super().paint(p, option, index)
        lines = index.data(self.FIGURES) or ()
        if not any(lines):
            return
        p.save()
        font = QFont(option.font)
        font.setPointSizeF(8)
        p.setFont(font)
        p.setPen(DIM)
        r = option.rect.adjusted(0, 6, -10, -6)
        h = r.height() // max(len(lines), 1)
        for i, text in enumerate(lines):
            p.drawText(r.x(), r.y() + i * h, r.width(), h, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, text)
        p.restore()


class Main(QMainWindow):
    """The first tab is the network (network.py). The others belong to one device, `link`: its routing, its
    preamps or analog card (built by its Box / Node), its streams and its other values. They are built anew
    when another device is chosen or the device turns out to be another one."""

    def __init__(self, targets=(), browse=True):
        super().__init__()
        self.setWindowTitle("AES67 device control")
        # folded sections of the device's matrix, by title
        self.closed_rows, self.closed_cols = set(), {"AES67 RX without stream"}
        self.rx_sig = self.sap_sig = None
        self.sap = Sap()
        self.sap.changed.connect(self.streams_changed)
        self.levels = Levels()
        self.last_t = 0.0               # time of the last level packets
        self.net = Network(self.sap)
        self.net.said.connect(self.say)
        self.net.changed.connect(self.show_info)
        self.link = Link(self.sap)      # no device chosen yet: the pages of none, switched off
        self.paged = None               # the Box / Node the pages were built for
        self.described = ""             # what it is made of, for the line at the bottom
        self.props = {}                 # Device page: object number -> widget
        self.bt = None                  # ... its Bluetooth transmitter section (build_transmitter), None without
        self.bt_names = {}              # address -> name of the Bluetooth devices the scans found
        self.bt_scan = 0.0              # time of the last click on Scan

        central = QWidget()
        central.setObjectName("central")
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        bar = QFrame()
        bar.setObjectName("bar")
        b = QHBoxLayout(bar)
        b.setContentsMargins(16, 10, 16, 10)
        self.led = QLabel("●")
        self.name = label("", "title")
        self.info = label("", "dim")
        # audio clock source: only shown for a bitstream with clock select (AES50 cores)
        self.clk_label = label("Clock", "dim")
        self.clk_box = QComboBox()
        self.clk_box.setToolTip("Audio clock source. Automatic: AES67 (PTP) while its port receives, else the first AES50 port "
                                "with a link. The AES50 port that gives the clock is the AES50 slave, all others are masters.")
        self.clk_box.activated.connect(lambda index: self.link.set_clock(index))
        self.clk_ports = 0
        self.side_btn = QPushButton("Devices")
        self.side_btn.setObjectName("side")
        self.side_btn.setCheckable(True)
        self.side_btn.setToolTip("Shows or hides the list of the devices at the right")
        self.side_btn.setChecked(QSettings("OpenMixerProject", "aes67ctrl").value("window/devices", "true") != "false")
        self.side_btn.toggled.connect(self.show_side)
        b.addWidget(self.led)
        b.addWidget(self.name)
        b.addSpacing(12)
        b.addWidget(self.info, 1)
        b.addWidget(self.clk_label)
        b.addWidget(self.clk_box)
        b.addSpacing(12)
        b.addWidget(self.side_btn)
        root.addWidget(bar)

        self.tabs = QTabWidget()
        self.net_page = NetworkPage(self.net)
        self.tabs.addTab(self.net_page, "Network")
        self.tabs.currentChanged.connect(lambda _index: self.show_info())
        # the devices, at the right: the one chosen there is the one the pages after Network belong to
        self.side = QFrame()
        self.side.setObjectName("side")
        self.side.setFixedWidth(260)
        s = QVBoxLayout(self.side)
        s.setContentsMargins(0, 10, 0, 10)
        head = label("Devices", "dim")
        head.setContentsMargins(12, 0, 12, 4)
        s.addWidget(head)
        self.devices = QListWidget()
        self.devices.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.devices.setItemDelegate(DeviceItem(self.devices))
        self.devices.itemClicked.connect(self.picked)
        self.devices.itemActivated.connect(self.picked)
        s.addWidget(self.devices, 1)
        self.addr = QLineEdit()
        self.addr.setPlaceholderText("add: address or address:port")
        self.addr.setToolTip("A device mDNS does not find")
        self.addr.returnPressed.connect(lambda: (self.open(self.addr.text()), self.addr.clear()))
        add = QHBoxLayout()
        add.setContentsMargins(10, 6, 10, 0)
        add.addWidget(self.addr)
        s.addLayout(add)
        self.side.setVisible(self.side_btn.isChecked())
        self.net.changed.connect(self.show_devices)
        body = QHBoxLayout()
        body.setSpacing(0)
        body.addWidget(self.tabs, 1)
        body.addWidget(self.side)
        root.addLayout(body, 1)
        foot = QHBoxLayout()
        foot.setContentsMargins(16, 4, 16, 6)
        self.build_info = label("", "dim")
        self.msg = label("", "bad")                 # what a device refused, for a moment
        foot.addWidget(self.build_info, 1)
        foot.addWidget(self.msg)
        root.addLayout(foot)
        self.msg_timer = QTimer(self)
        self.msg_timer.setSingleShot(True)
        self.msg_timer.timeout.connect(lambda: self.msg.setText(""))

        self.link.changed.connect(self.refresh)
        self.link.rebuilt.connect(self.set_device)
        self.set_device()
        self.meter_timer = QTimer(self)
        self.meter_timer.timeout.connect(self.show_levels)
        self.meter_timer.start(50)

        self.browser = Browser() if browse else None
        if browse:
            self.browser.found.connect(self.found)
        for target in targets:
            self.open(target, choose=target == targets[0])

    dev = property(lambda self: self.link.dev)      # of the chosen device
    oca = property(lambda self: self.link.oca)

    # ---- the devices
    def found(self, name, ip, port):
        """mDNS: every device is part of the network; the first one found is the one the pages show."""
        self.listed(self.net.link(ip, port, name), choose=not self.link.oca.host)

    def open(self, target, choose=True):
        """host or host:port, as typed."""
        host, _, port = target.strip().partition(":")
        if host:
            self.listed(self.net.link(host, int(port) if port.isdigit() else None), choose)

    def listed(self, link, choose):
        self.show_devices()
        if choose:
            self.select(link)

    def show_devices(self):
        """The list at the right: every device with its state, the chosen one marked."""
        color = {"connected": GREEN, "connecting": AMBER}
        w = self.devices
        for row, link in enumerate(self.net.links):
            item = w.item(row) or QListWidgetItem(w)
            temps = [link.temp[ono] for ono in link.dev.probe.temps if link.temp.get(ono) is not None]
            sent, received = link.dev.traffic() if link.patchable() else (0, 0)
            figures = (" / ".join(f"{t:.0f} °C" for t in temps), f"↑ {sent / 1e6:.1f}  ↓ {received / 1e6:.1f} Mbit/s" if sent + received else "")
            sig = (link.key(), link.title(), link.state, figures, round(sent), round(received))
            if item.data(Qt.ItemDataRole.UserRole) != sig:
                item.setData(Qt.ItemDataRole.UserRole, sig)
                # two lines always: the figures at the right stand one over the other
                item.setText(f"{link.title()}\n{link.oca.host}" if link.title() != link.oca.host else f"{link.oca.host}\n")
                item.setData(DeviceItem.FIGURES, figures)
                item.setToolTip(f"{link.key()}: {link.state}" + (f"\nstreams: sends {mbit(sent)}, receives {mbit(received)}"
                                                                 "  (worked out from the streams that are on)"
                                                                 if sent + received else ""))
                item.setIcon(dot(color.get(link.state, RED)))
        row = next((i for i, link in enumerate(self.net.links) if link is self.link), -1)
        if w.currentRow() != row:
            w.setCurrentRow(row)

    def picked(self, item):
        """A click in the list: the pages are those of that device, and one of them is shown."""
        row = self.devices.row(item)
        if 0 <= row < len(self.net.links):
            self.select(self.net.links[row])
            if self.tabs.currentIndex() == 0 and self.tabs.count() > 1:
                self.tabs.setCurrentIndex(1)

    def show_side(self, on):
        self.side.setVisible(on)
        QSettings("OpenMixerProject", "aes67ctrl").setValue("window/devices", "true" if on else "false")

    def select(self, link):
        """Another device for the pages."""
        old = self.link
        if link is old:
            return
        old.changed.disconnect(self.refresh)
        old.rebuilt.disconnect(self.set_device)
        old.watched = False
        self.link = link
        link.watched = True
        link.changed.connect(self.refresh)
        link.rebuilt.connect(self.set_device)
        self.set_device()
        self.show_devices()
        link.poll()

    # ---- pages
    def set_device(self):
        """(Re)build the pages for the device of the link."""
        if self.paged:
            self.paged.forget_page()
        dev = self.paged = self.link.dev
        self.rx_sig = self.sap_sig = None
        current = self.tabs.currentIndex()
        while self.tabs.count() > 1:
            page = self.tabs.widget(1)
            self.tabs.removeTab(1)
            page.deleteLater()
        self.build_routing()
        for title, page in dev.pages():             # preamps / analog card, signal processing
            self.tabs.addTab(page, title)
        self.build_streams()
        self.build_device()
        self.tabs.setCurrentIndex(min(max(current, 0), self.tabs.count() - 1))
        self.fit_clock()
        self.described = dev.describe() if dev.probe.blocks else ""
        self.refresh()

    def enable(self):
        on = self.oca.online and self.link.ready
        for i in range(1, self.tabs.count()):
            self.tabs.widget(i).setEnabled(on)
        self.clk_box.setEnabled(on)

    def build_routing(self):
        """The Routing page: the same pane as the Network page (widgets.MatrixPane), fed by the device."""
        d = self.dev
        legend = ("amber inputs  ·  blue received streams  ·  violet streams on the network (a crosspoint subscribes them)  ·  "
                  "outputs take stream channels, TX streams take inputs: the next channel of a stream in its free row"
                  + ("  ·  an input on an output is a local route, added to what plays there" if getattr(d, "route", None) else "")
                  if d.named else
                  "amber A/D inputs  ·  green AES50  ·  blue received streams  ·  violet streams on the network "
                  "(a crosspoint subscribes them)")
        self.routing = MatrixPane(self.closed_rows, self.closed_cols, f"columns: sources  ·  {legend}")
        d.tools(self.routing.tools)
        self.matrix = self.routing.matrix
        self.matrix.value_of = d.value
        self.matrix.fits = d.fits
        self.matrix.clicked.connect(self.matrix_click)
        self.tabs.addTab(self.routing, "Routing")

    def build_streams(self):
        d = self.dev
        page = page_widget()
        v = QVBoxLayout(page)
        v.setContentsMargins(16, 6, 16, 16)
        v.setSpacing(8)

        v.addWidget(label(f"Received by the {d.what}", "h2"))
        self.rx_box = QVBoxLayout()
        self.rx_box.setSpacing(6)
        v.addLayout(self.rx_box)

        v.addWidget(label("On the network", "h2"))
        self.sap_box = QVBoxLayout()
        self.sap_box.setSpacing(6)
        v.addLayout(self.sap_box)
        v.addWidget(label("announced with SAP, or added on the Network page (there: a stream that is not announced)", "dim"))

        v.addWidget(label(f"Sent by the {d.what}", "h2"))
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        heads = ["", "on"] + ["name"] * d.named + ["destination group", d.tx_label] + ["samples per packet"] * d.named
        for c, t in enumerate(heads):
            grid.addWidget(label(t, "dim"), 0, c)
        self.tx_rows = []
        for s in range(len(d.tx)):
            on = QCheckBox()
            on.clicked.connect(lambda checked, s=s: self.tx_edit(s, "active", checked))
            texts = {}
            for key, width in (("name", 200), ("dest", 170), ("ch", 260)):
                w = texts[key] = QLineEdit()
                w.setFixedWidth(width)
                w.editingFinished.connect(lambda s=s, key=key, w=w: self.tx_edit(s, key, w.text().strip()))
            spp = QSpinBox()
            spp.setRange(1, 255)
            spp.setKeyboardTracking(False)
            spp.valueChanged.connect(lambda x, s=s: self.tx_edit(s, "spp", x))
            cells = [label(f"TX {s + 1}", "chan"), on] + [texts["name"]] * d.named + [texts["dest"], texts["ch"]] + [spp] * d.named
            for c, w in enumerate(cells):
                grid.addWidget(w, s + 1, c)
            self.tx_rows.append((on, texts, spp))
        grid.setColumnStretch(len(heads), 1)
        v.addLayout(grid)
        v.addWidget(label("L24, port 5004; announced while on" if d.named else
                          "L24 / 48 kHz, 1 ms packets, port 5004; announced with SAP while on", "dim"))
        v.addStretch(1)
        self.tabs.addTab(scrolled(page), "Streams")

    def build_device(self):
        """The name, and an editor for every plain value of the blocks no other page shows (clock, network, ...)."""
        page = page_widget()
        v = QVBoxLayout(page)
        v.setContentsMargins(16, 6, 16, 16)
        v.setSpacing(8)
        v.addWidget(label("Device", "h2"))
        row = QHBoxLayout()
        self.name_edit = QLineEdit()
        self.name_edit.setFixedWidth(260)
        self.name_edit.editingFinished.connect(self.rename)
        name = label("Name", "dim")
        name.setFixedWidth(170)
        row.addWidget(name)
        row.addWidget(self.name_edit)
        row.addStretch(1)
        v.addLayout(row)
        self.props = {}
        self.bt = None
        roles = {block: {role: ono for ono, role, _cid in items} for block, items in self.dev.probe.panels}
        radio, speaker = roles.get("Bluetooth", {}), roles.get("BluetoothTransmitter", {})
        # the transmitter with a scan gets the list of what was found (build_transmitter) in place of these
        scan = {"Scan", "ScanResults"} <= set(radio) and {"Peer", "State"} <= set(speaker)
        for block, items in self.dev.probe.panels:
            if scan:
                items = [x for x in items if (block, x[1]) not in (
                    ("Bluetooth", "Scan"), ("Bluetooth", "ScanResults"),
                    ("BluetoothTransmitter", "State"), ("BluetoothTransmitter", "Disconnect"))]
            if not items:
                continue
            v.addWidget(label(spaced(block), "h2"))
            grid = QGridLayout()
            grid.setHorizontalSpacing(12)
            grid.setVerticalSpacing(6)
            grid.setColumnMinimumWidth(0, 170)
            for n, (ono, role, cid) in enumerate(items):
                fmt, writable, _ranged = BASIC[cid]
                name = spaced(role)
                if writable and fmt == "?" and role == "Disconnect":    # not a state: something to do
                    w = QPushButton("Disconnect")
                    w.clicked.connect(lambda _c, ono=ono: self.link.write(ono, "?", True))
                    grid.addWidget(w, n, 1, Qt.AlignmentFlag.AlignLeft)
                    continue
                w = self.props[ono] = self.editor(ono, fmt, level(cid)) if writable else QLabel("")
                if writable and fmt == "?" and role == "Enabled":   # channels come and go with a feature (the
                    w.clicked.connect(lambda _on, link=self.link:   # Bluetooth audio: "BT 1" / "BT 2")
                                      QTimer.singleShot(1500, link.look))
                if scan and block == "BluetoothTransmitter" and role == "Peer":
                    name = "Speaker"
                    w.setPlaceholderText("none: Scan, then Connect")
                    w.setToolTip("Address of the loudspeaker or headphones the node plays to, AA:BB:CC:DD:EE:FF.\n"
                                 "Connect in the list below writes it; it can be typed too (a speaker that was "
                                 "paired before need not be found by a scan).")
                    cell = QHBoxLayout()
                    cell.setSpacing(10)
                    cell.addWidget(w)
                    self.build_transmitter(cell, radio, speaker)
                    grid.addWidget(label(name, "dim"), n, 0)
                    grid.addLayout(cell, n, 1)
                    continue
                grid.addWidget(label(name, "dim"), n, 0)
                grid.addWidget(w, n, 1)
            grid.setColumnStretch(2, 1)
            v.addLayout(grid)
            if scan and block == "BluetoothTransmitter":
                v.addLayout(self.bt["box"])
        v.addStretch(1)
        self.tabs.addTab(scrolled(page), "Device")

    def build_transmitter(self, cell, radio, speaker):
        """The Bluetooth transmitter: beside the address of its speaker what that is and the state of the link,
        below it the scan and the devices it found, each with a button to connect to it.
        radio, speaker: role -> object number of the blocks "Bluetooth" and "BluetoothTransmitter"."""
        state = label("", "dim")
        drop = QPushButton("Disconnect")
        drop.setToolTip("Drop the link and forget the speaker (its pairing is kept)")
        drop.clicked.connect(lambda: self.bt_connect(""))
        cell.addWidget(state)
        cell.addWidget(drop)
        cell.addStretch(1)
        box = QVBoxLayout()
        box.setSpacing(6)
        row = QHBoxLayout()
        head = label("Devices in range", "dim")
        head.setFixedWidth(170)
        scan = QPushButton("Scan")
        scan.clicked.connect(self.bt_start_scan)
        note = label("", "dim")
        row.addWidget(head)
        row.addWidget(scan)
        row.addWidget(note)
        row.addStretch(1)
        box.addLayout(row)
        found = QVBoxLayout()
        found.setSpacing(6)
        found.setContentsMargins(182, 0, 0, 0)      # under the values of the section
        box.addLayout(found)
        self.bt = {"radio": radio, "speaker": speaker, "state": state, "drop": drop, "scan": scan, "note": note,
                   "box": box, "found": found, "sig": None}

    def bt_start_scan(self):
        self.bt_scan = time.monotonic()
        self.link.write(self.bt["radio"]["Scan"], "?", True)
        self.show_transmitter()
        QTimer.singleShot(11500, self.link.poll)    # the inquiry takes 10 s, its results come at the end

    def bt_connect(self, addr):
        """The speaker of the transmitter is another one, "": none. The device connects to it by itself."""
        ono = self.bt["speaker"]["Peer"]
        self.link.write(ono, "s", addr)
        self.link.values[ono] = (addr, None, None)
        self.show_prop(self.props[ono], addr)
        self.show_transmitter()
        QTimer.singleShot(int(self.link.HOLD * 1000) + 100, self.link.poll)

    def show_transmitter(self):
        bt, values = self.bt, self.link.values

        def value(block, role, default):
            return values.get(bt[block].get(role), (default,))[0]
        peer = value("speaker", "Peer", "").upper()
        state = value("speaker", "State", "")
        on = bool(value("speaker", "Enabled", True))
        radio = bool(value("radio", "RadioOn", True))
        scanning = bool(value("radio", "Scan", False)) or time.monotonic() - self.bt_scan < 2.5
        devices = []
        for entry in value("radio", "ScanResults", "").split(";"):
            addr, _, name = entry.strip().partition(" ")
            if addr and addr.strip("0:"):           # all zeros: no device (a failed name request of the device)
                devices.append((addr.upper(), name.strip()))
                if name.strip():
                    self.bt_names[addr.upper()] = name.strip()

        bt["state"].setText("   ·   ".join(x for x in (self.bt_names.get(peer, ""), state if peer else "") if x))
        bt["drop"].setVisible(bool(peer))
        bt["scan"].setEnabled(radio and not scanning)
        scanned = self.bt_scan > 0 or bool(devices)
        bt["note"].setText("scanning, about 10 s …" if scanning else
                           "the Bluetooth radio is off: enable the transmitter first" if not radio else
                           "put the speaker into pairing mode, then scan" if not scanned else
                           "nothing found - is the speaker in pairing mode?" if not devices else "")
        sig = (tuple(devices), peer, on, state in ("connected", "streaming"))
        if sig == bt["sig"]:
            return
        bt["sig"] = sig
        clear_layout(bt["found"])
        for addr, name in devices:
            row = QFrame()
            row.setObjectName("row")
            row.setMaximumWidth(560)
            row.setMinimumHeight(42)
            h = QHBoxLayout(row)
            h.setContentsMargins(12, 6, 8, 6)
            title = label(name or "(no name)", "chan" if name else "dim")
            title.setMinimumWidth(200)
            h.addWidget(title)
            h.addWidget(label(addr, "dim"))
            h.addStretch(1)
            if addr == peer:
                h.addWidget(label("connected" if sig[3] else "chosen", "dim"))
                h.addSpacing(8)
            else:
                go = QPushButton("Connect")
                go.setEnabled(on)
                go.setToolTip("" if on else "enable the transmitter first")
                go.clicked.connect(lambda _c, addr=addr: self.bt_connect(addr))
                h.addWidget(go)
            bt["found"].addWidget(row)

    def editor(self, ono, fmt, level=5):
        names, enabled = self.dev.probe.choices.get(ono, ([], []))
        if names:                                   # a switch: the positions as the device names them
            w = QComboBox()
            w.addItems(names)
            self.fit_choice(w, enabled)
            w.setMinimumWidth(260)
            w.activated.connect(lambda x: self.link.write(ono, fmt, x, level=level))
        elif fmt == "?":
            w = QCheckBox()
            w.clicked.connect(lambda on: self.link.write(ono, fmt, on))
        elif fmt == "s":
            w = QLineEdit()
            w.setFixedWidth(260)
            w.editingFinished.connect(lambda: self.write_text(ono, w))
        else:
            w = QSpinBox()
            w.setRange(-2 ** 31, 2 ** 31 - 1)       # the device says its range with the value
            w.setFixedWidth(120)
            w.setKeyboardTracking(False)
            w.valueChanged.connect(lambda x: self.link.write(ono, fmt, x, level=level))
        return w

    @staticmethod
    def fit_choice(w, enabled):
        """Which positions of a switch can be chosen, as the device says now (it may depend on other settings)."""
        enabled = list(enabled[:w.count()])
        if w.property("enabled_positions") == enabled:
            return
        w.setProperty("enabled_positions", enabled)
        for i, on in enumerate(enabled):
            w.model().item(i).setEnabled(on)
            w.setItemData(i, None if on else "the device does not offer this position now",
                          Qt.ItemDataRole.ToolTipRole)
        few = sum(enabled) < 2                      # nothing to choose: shown, not opened
        w.setEnabled(not few)
        w.setToolTip("the device offers no other position now" if few else "")

    def write_text(self, ono, w):
        if w.isModified():
            w.setModified(False)
            self.link.write(ono, "s", w.text())

    def rename(self):
        text = self.name_edit.text().strip()
        if self.name_edit.isModified() and text:    # OcaDeviceManager.SetDeviceName
            self.name_edit.setModified(False)
            self.link.write(ONO_DEVMGR, "s", text, level=3, index=5)

    # ---- device -> window
    @staticmethod
    def clock_name(source):
        """Name of a clock source as the box numbers them."""
        if source is None:
            return "?"
        return ("none", "AES67")[source] if source < 2 else f"AES50 {chr(ord('A') + source - 2)}"

    def fit_clock(self):
        """Clock source selector for what the bitstream has."""
        ports = self.dev.clock_ports()
        if ports != self.clk_ports or not self.clk_box.count():
            self.clk_ports = ports
            self.clk_box.clear()
            self.clk_box.addItems(["Automatic", "AES67"] + [self.clock_name(2 + k) for k in range(ports)])

    def refresh(self):
        """The state of the link is another: connection, end of a poll round, or a change made here."""
        link = self.link
        self.enable()
        self.show_info()
        source = link.clk["source"]
        if source is not None and source < self.clk_box.count() and not self.clk_box.view().isVisible():
            self.clk_box.setCurrentIndex(source)
        if not self.name_edit.hasFocus() and link.fresh(ONO_DEVMGR):
            self.name_edit.setText(link.name)
        for ono, w in self.props.items():
            if isinstance(w, QComboBox) and ono in self.dev.probe.choices:
                self.fit_choice(w, self.dev.probe.choices[ono][1])
            if ono in link.values and not w.hasFocus() and link.fresh(ono):
                self.show_prop(w, *link.values[ono])
        if self.bt:
            self.show_transmitter()
        self.streams_changed()
        if not self.oca.online:
            self.levels.configure(self.levels.ifip, {})

    @staticmethod
    def show_prop(w, value, lo=None, hi=None):
        w.blockSignals(True)
        if isinstance(w, QCheckBox):
            w.setChecked(value)
        elif isinstance(w, QComboBox):
            if not w.view().isVisible():
                w.setCurrentIndex(value if 0 <= value < w.count() else -1)
        elif isinstance(w, QSpinBox):
            if lo is not None and lo <= value <= hi:
                w.setRange(lo, hi)
            w.setValue(value)
        else:                                       # text to edit, or the label of a sensor
            w.setText(("yes" if value else "no") if isinstance(value, bool) else str(value))
        w.blockSignals(False)

    def show_info(self):
        """The bar at the top: the network on its page, else the device."""
        color = {"connected": GREEN, "connecting": AMBER}
        network = self.tabs.currentIndex() == 0
        self.build_info.setText("" if network else self.described)
        for w in (self.clk_label, self.clk_box):
            w.setVisible(self.clk_ports > 0 and not network)
        if network:
            links = self.net.links
            self.led.setStyleSheet(f"color: {(GREEN if links and all(x.patchable() for x in links) else AMBER if links else DIM).name()};")
            self.name.setText("Network")
            self.info.setText("   ·   ".join(f"<span style='color:{color.get(x.state, RED).name()}'>●</span> {x.title()}"
                                             for x in links) or "looking for devices …")
            return
        link = self.link
        self.led.setStyleSheet(f"color: {color.get(link.state, RED).name()};")
        self.name.setText(link.name if link.oca.online else "")
        if not link.oca.online:
            self.info.setText("looking for a device …" if not link.oca.host else f"{link.oca.host}: {link.state}")
            return
        lock = "locked" if link.ptp["locked"] else "not locked"
        parts = [str(link.oca.host), f"PTP {link.ptp['role']}, {lock}", f"GM {link.ptp['gm']}"]
        temps = [link.temp[ono] for ono in link.dev.probe.temps if ono in link.temp]
        if temps:
            parts.append(" / ".join(f"{t:.1f} °C" if t is not None else "no temperature" for t in temps))
        if self.clk_ports:
            parts.append(f"clock from {self.clock_name(link.clk['active'])}")
            for k in range(self.clk_ports):
                up = link.clk["link"].get(k)
                dot = (GREEN if up else RED if up is not None else DIM).name()
                parts.append(f"<span style='color:{dot}'>●</span> {self.clock_name(2 + k)} "
                             + ("link" if up else "no link" if up is not None else "?"))
        self.info.setText("   ·   ".join(parts))

    # ---- streams: state -> matrix, stream lists, meters
    def streams_changed(self):
        d = self.dev
        rows = d.rows()                             # first: shown() goes by the rows as of the last rows()
        self.routing.show_state(rows, d.groups(), d.shown(), d.also())
        self.show_stream_lists()
        if self.oca.online:
            self.levels.configure(local_ip(self.oca.ip() or self.oca.host),
                                  {(t["dest"], RTP_PORT): len(t["ch"]) for t in d.tx if t["active"] and t["dest"] and t["ch"]})

    def show_stream_lists(self):
        d = self.dev
        for s, (on, texts, spp) in enumerate(self.tx_rows):
            t = d.tx[s]
            on.setChecked(t["active"])
            for key, w in texts.items():
                if not w.hasFocus():
                    w.setText(",".join(str(c + 1) for c in t["ch"]) if key == "ch" else t[key])
            if not spp.hasFocus():
                spp.blockSignals(True)
                spp.setValue(t["spp"])
                spp.blockSignals(False)

        sig = repr([(r["active"], r["addr"], r["ch"], d.stream_name(r)) for r in d.rx])
        if sig != self.rx_sig:                      # delay is edited in place, not part of the signature
            self.rx_sig = sig
            clear_layout(self.rx_box)
            for s, r in enumerate(d.rx):
                if not r["active"] or not r["addr"]:
                    continue
                row = QFrame()
                row.setObjectName("row")
                h = QHBoxLayout(row)
                h.setContentsMargins(12, 6, 8, 6)
                name = label(d.stream_name(r), "chan")
                name.setMinimumWidth(220)
                delay = QSpinBox()
                delay.setRange(0, 255)
                delay.setSuffix(" samples")
                delay.setValue(r["delay"])
                delay.valueChanged.connect(lambda v, s=s: d.set_rx(s, "delay", v))
                drop = QPushButton("Unsubscribe")
                drop.clicked.connect(lambda _c, s=s: self.unsubscribe(s))
                h.addWidget(name)
                h.addWidget(label(f"{r['addr'][0]}:{r['addr'][1]}", "dim"))
                h.addSpacing(16)
                chans = ",".join("-" if c == OFF else str(c + 1) for c in r["ch"])
                if d.named:                         # the outputs are the patch: to edit
                    h.addWidget(label(f"{len(r['ch'])} ch  →  outputs", "dim"))
                    outs = QLineEdit(chans)
                    outs.setFixedWidth(150)
                    outs.editingFinished.connect(lambda s=s, w=outs: self.rx_edit(s, w.text()))
                    h.addWidget(outs)
                else:
                    h.addWidget(label(f"{len(r['ch'])} ch  →  RX {chans}", "dim"))
                h.addStretch(1)
                h.addWidget(label("playout delay", "dim"))
                h.addWidget(delay)
                h.addWidget(drop)
                self.rx_box.addWidget(row)
            if not self.rx_box.count():
                self.rx_box.addWidget(label("no stream subscribed", "dim"))

        have = d.subscribed()
        items = sorted(self.sap.streams.items(), key=lambda x: x[1]["name"])
        sig = repr([(k, i, k in have, d.own(i), d.refuses(i)) for k, i in items])
        if sig != self.sap_sig:
            self.sap_sig = sig
            clear_layout(self.sap_box)
            for key, info in items:
                row = QFrame()
                row.setObjectName("row")
                h = QHBoxLayout(row)
                h.setContentsMargins(12, 6, 8, 6)
                name = label(info["name"], "chan")
                name.setMinimumWidth(220)
                h.addWidget(name)
                h.addWidget(label(f"{info['group']}:{info['port']}   ·   {info['format']}   ·   " + (f"from {info['origin']}" if info["origin"] else "added by hand"), "dim"))
                h.addStretch(1)
                why = d.refuses(info)
                if d.own(info):
                    h.addWidget(label(f"sent by this {d.what}", "dim"))
                elif key in have:
                    h.addWidget(label("subscribed", "dim"))
                elif why:
                    h.addWidget(label(why, "bad"))
                else:
                    btn = QPushButton("Subscribe")
                    btn.clicked.connect(lambda _c, key=key, info=info: self.subscribe(key, info))
                    h.addWidget(btn)
                self.sap_box.addWidget(row)
            if not items:
                self.sap_box.addWidget(label("no stream yet (SAP repeats every 30 s or slower)", "dim"))

    def show_levels(self):
        d = self.dev
        peaks = self.levels.take()
        if peaks:                                   # keep the last values between packets
            self.last_t = time.monotonic()
        elif time.monotonic() - self.last_t < 0.5:
            return
        tx_db = []                                  # per TX slot: level per channel of the stream, None without packets
        for t in d.tx:
            p = peaks.get((t["dest"], RTP_PORT)) if t["active"] else None
            tx_db.append([to_db(int(x)) for x in p] if p is not None else None)
        row_db, in_db = d.levels(tx_db)
        for s, db in zip(d.strips, in_db):
            s.meter.feed(db)
        if row_db != self.matrix.row_db:
            self.matrix.row_db = row_db
            self.matrix.update(0, 0, self.matrix.LEFT, self.matrix.height())

    # ---- window -> device. A change is shown at once (and on the Network page): link.changed
    def say(self, text):
        self.msg.setText(text)
        self.msg_timer.start(8000)

    def matrix_click(self, row, key, toggle):
        self.dev.click(row, key, toggle)
        self.dev.tidy()
        self.link.changed.emit()                    # rows and columns follow the streams

    def subscribe(self, addr, info):
        self.dev.subscribe(addr, info["n"], info["name"], info["spp"])
        self.link.changed.emit()

    def unsubscribe(self, slot):
        self.dev.unsubscribe(slot)
        self.link.changed.emit()

    def tx_edit(self, slot, key, value):
        d = self.dev
        if key == "ch":
            ch = numbers(value, 1, d.tx_span)
            if ch and len(ch) <= STREAM_CHANNELS:
                d.set_tx(slot, key, [c - 1 for c in ch])
        else:
            d.set_tx(slot, key, value)
        self.link.changed.emit()

    def rx_edit(self, slot, text):                  # node: the outputs of a received stream
        ch = numbers(",".join(str(OFF + 1) if x.strip() == "-" else x for x in text.split(",")), 1, 256)
        if ch and len(ch) <= STREAM_CHANNELS:
            self.dev.set_rx(slot, "ch", [c - 1 for c in ch])
        self.rx_sig = None                          # show what is set, whatever was typed
        self.link.changed.emit()


def main():
    args = sys.argv[1:]
    app = QApplication(sys.argv)
    app.setStyleSheet(STYLE)
    win = Main([a for a in args if not a.startswith("-")], browse="-n" not in args)
    win.resize(1240, 1130)
    win.show()
    sys.exit(app.exec())
