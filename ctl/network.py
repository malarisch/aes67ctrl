"""All devices at once: the patch of the whole network as one matrix. A crosspoint patches an input of one
device to an output of another (or of the same one); the AES67 streams for that are made and subscribed
here, as plan.py decides. Nothing is kept in this program: the patch is read from the streams and routes
the devices have, so what is set on the pages of a device shows up here too."""
import html
import re

from PyQt6.QtCore import QObject, QSettings, Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QLineEdit, QPushButton, QSpinBox

from . import plan
from .link import Link
from .net import RTP_PORT
from .oca import OCA_PORT
from .devices import STREAM_CHANNELS, parse_addr
from .widgets import CYAN, VIOLET, MatrixPane, label, scrolled


class Network(QObject):
    """The devices (a Link each) and the patch between them."""
    changed = pyqtSignal()              # a device, or the state of one, is another
    said = pyqtSignal(str)

    def __init__(self, sap):
        super().__init__()
        self.sap = sap
        self.links = []
        self.poll_timer = QTimer(self)
        self.poll_timer.timeout.connect(lambda: [link.poll() for link in self.links])
        self.poll_timer.start(2000)
        self.soon = QTimer(self)        # many devices change at once: one signal for all
        self.soon.setSingleShot(True)
        self.soon.setInterval(20)
        self.soon.timeout.connect(self.changed.emit)

    def link(self, host, port=None, label=""):
        """The Link for a device, a new one if it is not known yet."""
        for link in self.links:
            if link.oca.host == host and port in (None, link.oca.port):
                return link
        link = Link(self.sap, host, port or OCA_PORT, label)
        link.changed.connect(self.soon.start)
        link.said.connect(self.said.emit)
        self.links.append(link)
        self.soon.start()
        return link

    def devices(self):
        """{key: Link} of the devices that can be patched now."""
        return {link.key(): link for link in self.links if link.patchable()}

    def titles(self):
        """{key: name} of the devices, told apart by their address where two have the same name."""
        links = self.devices()
        names = [link.title() for link in links.values()]
        return {key: link.title() if names.count(link.title()) == 1 else f"{link.title()} ({link.oca.host})"
                for key, link in links.items()}

    def groups(self):
        """{key: [group address per TX slot]} for new streams: the address the slot has, if it is a group no
        other slot has and the slot is off, else 239.69.<last number of the device's address>.<free number>."""
        links = self.devices()
        dests = [t["dest"] for link in links.values() for t in link.dev.tx if t["dest"]]
        taken = set(dests) | {group for group, _port in self.sap.streams}
        out = {}
        for key, link in links.items():
            m = re.fullmatch(r"\d+\.\d+\.\d+\.(\d+)", link.oca.ip() or link.oca.host)
            net = int(m[1]) if m else 0
            out[key] = []
            for slot, t in enumerate(link.dev.tx):
                m = re.match(r"(\d+)\.", t["dest"])
                group = t["dest"]
                if t["active"] or not m or not 224 <= int(m[1]) <= 239 or dests.count(group) > 1:
                    numbers = [slot + 1] + list(range(1, 255))
                    group = next((g for g in (f"239.69.{net}.{n}" for n in numbers) if g not in taken), f"239.69.{net}.{slot + 1}")
                taken.add(group)
                out[key].append(group)
        return out

    def infos(self):
        """The devices as plan.py wants them."""
        titles, groups, devs = self.titles(), self.groups(), {}
        for key, link in self.devices().items():
            devs[key] = dict(link.dev.net_info(), name=titles[key], rate=link.dev.probe.rate, groups=groups[key],
                             outs={out: name for out, name, _title in link.dev.net_outs()})
        return devs

    def foreign(self):
        """The streams from elsewhere: {(group, port): info} of those on the network (announced, or added
        here by hand) that no device here sends. They are sources of the patch like the inputs."""
        sent = {(t["dest"], RTP_PORT) for link in self.links for t in link.dev.tx if t["active"]}
        return {key: info for key, info in sorted(self.sap.streams.items(), key=lambda x: x[1]["name"])
                if key not in sent and not any(link.dev.own(info) for link in self.links)}

    def heard(self, devs):
        """{(device, output): (address of a stream, channel of it)} of all the devices receive."""
        return {(key, out): (r["addr"], i) for key, d in devs.items() for r in d["rx"] if r
                for i, outs in enumerate(r["feeds"]) for out in outs}

    def patch_stream(self, dst, addr, i, toggle):
        """A click: channel i of a stream from elsewhere to output (device, output), or away from it."""
        info, link = self.sap.streams.get(addr), self.devices().get(dst[0])
        if not info or not link:
            return
        why = link.dev.refuses(info)
        if why and addr not in link.dev.subscribed():
            return self.said.emit(f"{link.title()} cannot receive {info['name']}: {why}")
        devs = self.infos()
        con = plan.connections(devs)
        if dst in con:                              # what plays there now makes room first
            del con[dst]
            self.change(devs, con)
        link.dev.net_stream(dst[1], info, i, toggle)
        link.dev.tidy()
        link.dev.flush()
        self.changed.emit()

    def patch(self, dst, src, toggle):
        """A click: source (device, source) to output (device, output), or away from it."""
        devs = self.infos()
        con = plan.connections(devs)
        if con.get(dst) != src:
            con[dst] = src
        elif toggle:
            del con[dst]
        else:
            return
        self.change(devs, con)

    def repack(self):
        devs = self.infos()
        self.change(devs, plan.connections(devs), repack=True)

    def change(self, devs, con, repack=False):
        try:
            todo = plan.plan(devs, con, repack)
        except plan.Refused as e:
            return self.said.emit(str(e))
        links = self.devices()
        dev = {key: link.dev for key, link in links.items()}
        for b, out in todo["clear"]:
            dev[b].net_clear(out)
        for a, slot in todo["tx_off"]:
            dev[a].net_tx_off(slot)
        for b, slot in todo["rx_off"]:
            dev[b].net_rx_off(slot)
        for a, slot, dest, entries, spp in todo["tx"]:
            dev[a].net_tx(slot, dest, entries, spp)
        for b, slot, addr, entries, spp, a, tx_slot in todo["rx"]:
            dev[b].net_rx(slot, addr, entries, spp, f"{devs[a]['name']} TX {tx_slot + 1}"[:31])
        for b, out, src in todo["routes"]:
            dev[b].net_route(out, src)
        for d in dev.values():
            d.tidy()
            d.flush()
        for note in todo["notes"]:
            self.said.emit(note)
        self.changed.emit()


class NetworkPage(MatrixPane):
    """The matrix of all inputs and all outputs, and the list of the streams that carry the patch. The matrix
    is the one of the Routing page of a device, and is made of what the devices show there: their inputs as
    the same groups of columns (Device.sources()), their outputs as the same rows. The name of a device
    stands over its blocks each way, and the blocks are those of its own page ("A/D inputs", "MADI 1 in",
    "AES50 RX"; "D/A", "UltraNet"), which fold. A block of more than eight channels starts folded; which
    blocks are folded is kept in the settings of this program, by device and block."""
    ELSEWHERE = "AES67 streams from elsewhere"
    STORE = ("network/rows", "network/columns")     # settings: titles of the sections "seen" and "folded"

    def __init__(self, net):
        self.seen, closed = [], []      # per rows, columns: titles of the sections that have been shown, folded
        for store in self.STORE:
            kept = [QSettings("OpenMixerProject", "aes67ctrl").value(f"{store}/{what}") or [] for what in ("seen", "folded")]
            kept = [set([x] if isinstance(x, str) else x) for x in kept]    # a list of one comes back as a text
            self.seen.append(kept[0])
            closed.append(kept[1])
        super().__init__(closed[0], closed[1],
                         "columns: the inputs of all devices, and the streams from elsewhere (blue: received)  ·  rows: "
                         "the outputs  ·  a crosspoint patches, also from one device to another: the AES67 streams for it "
                         "are set up and subscribed here  ·  “other”: the output plays a stream that is not known here")
        self.net = net
        self.rows = []                  # per row of the matrix: (device, output)
        self.value = {}                 # (device, source) -> the number that stands for it in Matrix.routing
        repack = QPushButton("Repack streams")
        repack.setToolTip("Makes the streams of the patch anew, as few and as full as possible.\n"
                          "Interrupts the audio of the streams that change.")
        repack.clicked.connect(net.repack)
        self.tools.addWidget(repack)
        self.matrix.fits = lambda row, col: row is None or row != col      # a node cannot play its own inputs
        self.matrix.value_of = lambda key: self.value.get(key[1:])
        self.matrix.clicked.connect(self.click)
        self.matrix.folded.connect(self.keep)
        v = self.layout()               # the streams go between the matrix and the legend
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(label("Streams", "h2"), 0, Qt.AlignmentFlag.AlignBottom)
        head.addStretch(1)
        head.addWidget(label("a stream from elsewhere that is not announced:   address", "dim"))
        self.new_addr = QLineEdit()
        self.new_addr.setPlaceholderText("239.69.5.1 or 239.69.5.1:5004")
        self.new_addr.setToolTip("The multicast group the stream is sent to, with :port if that is not 5004")
        self.new_addr.setFixedWidth(210)
        self.new_addr.returnPressed.connect(self.add_stream)
        self.new_name = QLineEdit()
        self.new_name.setPlaceholderText("as you like")
        self.new_name.setFixedWidth(150)
        self.new_name.returnPressed.connect(self.add_stream)
        self.new_n = QSpinBox()
        self.new_n.setRange(1, STREAM_CHANNELS)
        self.new_n.setValue(2)
        self.new_n.setSuffix(" ch")
        self.new_spp = QSpinBox()
        self.new_spp.setRange(1, 255)
        self.new_spp.setValue(48)
        self.new_spp.setSuffix(" samples / packet")
        self.new_spp.setToolTip("48 = 1 ms packets at 48 kHz, the AES67 default")
        add = QPushButton("Add")
        add.setToolTip("L24 at 48 kHz. The stream becomes a source in this matrix and in the one of every device,\n"
                       "and is kept by this program until it is removed in the list below.")
        add.clicked.connect(self.add_stream)
        for w in (self.new_addr, label("name", "dim"), self.new_name, self.new_n, self.new_spp, add):
            head.addWidget(w)
        v.insertLayout(2, head)
        self.streams = label("", "dim")
        self.streams.linkActivated.connect(self.remove_stream)
        self.streams.setTextFormat(Qt.TextFormat.RichText)
        self.streams.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        box = scrolled(self.streams)
        box.setFixedHeight(118)
        v.insertWidget(3, box)
        net.changed.connect(self.refresh)
        net.sap.changed.connect(self.refresh)
        self.refresh()

    def refresh(self):
        links, titles = self.net.devices(), self.net.titles()
        dst, hints, sections, groups, rows, value, names = [], [], [], [], [], {}, {}
        for key, link in links.items():
            d = link.dev
            node = key if not d.net_info()["local"] else None
            out = d.net_outs()
            for title in dict.fromkeys(t for _o, _name, t in out):
                mine = [(o, name) for o, name, t in out if t == title]
                sections.append((f"{titles[key]}  ·  {title}", len(dst), len(mine), node, titles[key], title))
                dst += [name for _o, name in mine]
                hints += [f"{titles[key]} {name}" for _o, name in mine]
                rows += [(key, o) for o, _name in mine]
            names[key] = {}
            for g in d.sources():                   # its columns as on its own page; the source is value - 1
                cols = [(text, d.value(k) - 1, name) for text, k, name in g["cols"]]
                groups.append(dict(g, section=f"{titles[key]}  ·  {g['section']}", device=titles[key], label=g["section"], kind=node,
                                   cols=[(text, ("net", key, s), f"{titles[key]} {name}") for text, s, name in cols]))
                for _text, s, name in cols:
                    value[(key, s)] = len(value) + 1
                    names[key][s] = name
        devs = self.net.infos()
        con = plan.connections(devs)
        foreign = self.net.foreign()
        heard = {row: src for row, src in self.net.heard(devs).items() if src[0] in foreign and row not in con}
        for addr, info in foreign.items() if links else ():
            ghost = not any(a == addr for a, _i in heard.values())     # as on the page of a device: blue is received
            groups.append({"title": info["name"], "section": self.ELSEWHERE, "color": VIOLET if ghost else CYAN,
                           "kind": None, "ghost": ghost,
                           "cols": [(str(i + 1), ("ext", addr, i), f"{info['name']} ch {i + 1}") for i in range(info["n"])]})
            for i in range(info["n"]):
                value[(addr, i)] = len(value) + 1
        m = self.matrix
        # a block that was never shown starts folded if it has more than eight channels; after that it is
        # as it was left, also when the program starts again
        size = [{s[0]: s[2] for s in sections}, {}]
        for g in groups:
            if g["section"] != self.ELSEWHERE:
                size[1][g["section"]] = size[1].get(g["section"], 0) + len(g["cols"])
        new = False
        for closed, seen, sizes in zip((m.closed_rows, m.closed_cols), self.seen, size):
            closed.update(t for t, n in sizes.items() if n > 8 and t not in seen)
            new = new or not seen.issuperset(sizes)
            seen.update(sizes)
        if new:
            self.keep()
        self.rows, self.value = rows, value
        routing = [value.get(con.get(row) or heard.get(row), 0) for row in rows]
        # an output that plays something the matrix cannot show: a stream nothing is known of, a route to
        # another kind of source
        marks = {i: "other" for i, (key, out) in enumerate(rows)
                 if (key, out) not in con and (key, out) not in heard and out in links[key].dev.net_playing()}
        self.show_state((dst, sections, hints), groups, routing, marks=marks)
        self.show_streams(devs, names, foreign)

    def keep(self):
        m = self.matrix
        for store, seen, closed in zip(self.STORE, self.seen, (m.closed_rows, m.closed_cols)):
            QSettings("OpenMixerProject", "aes67ctrl").setValue(f"{store}/seen", sorted(seen))
            QSettings("OpenMixerProject", "aes67ctrl").setValue(f"{store}/folded", sorted(closed & seen))

    def show_streams(self, devs, names, foreign):
        lines = []
        for a, slot, t, receivers in plan.streams(devs):
            what = ", ".join(names[a].get(src, "–") if src is not None else "–" for src in t["src"])
            who = ", ".join(devs[b]["name"] for b in receivers) or "no receiver here"
            lines.append(f"<span style='color:#d0d3d8'>{devs[a]['name']} TX {slot + 1}</span>&nbsp;&nbsp; {t['dest']}:{RTP_PORT}"
                         f"&nbsp;&nbsp;·&nbsp;&nbsp; {len(t['src'])} ch: {what} &nbsp;&nbsp;→&nbsp;&nbsp; {who}")
        for addr, info in foreign.items():
            who = ", ".join(d["name"] for d in devs.values() if any(r and r["addr"] == addr for r in d["rx"])) or "no receiver here"
            by_hand = addr in self.net.sap.manual and addr not in self.net.sap.heard
            lines.append(f"<span style='color:#d0d3d8'>{html.escape(info['name'])}</span>&nbsp;&nbsp; to {addr[0]}, port {addr[1]}"
                         f"&nbsp;&nbsp;·&nbsp;&nbsp; {info['format']}, " +
                         (f"added here &nbsp;<a style='color:#f2a93b' href='{addr[0]}:{addr[1]}'>remove</a>" if by_hand
                          else f"announced by {info['origin']}") + f" &nbsp;&nbsp;→&nbsp;&nbsp; {who}")
        self.streams.setText("<br>".join(lines) if lines else
                             ("no stream is sent" if devs else "no device yet – they are looked up with mDNS"))

    def click(self, row, key, toggle):
        if key[0] == "ext":
            self.net.patch_stream(self.rows[row], key[1], key[2], toggle)
        else:
            self.net.patch(self.rows[row], key[1:], toggle)

    def add_stream(self):
        addr, name = parse_addr(self.new_addr.text()), self.new_name.text().strip()
        if not addr and parse_addr(name):           # the address went into the other field
            addr, name = parse_addr(name), ""
        if not addr:
            return self.net.said.emit("that is not the address of a stream: it is a.b.c.d or a.b.c.d:port, e.g. 239.69.5.1")
        sent = {(t["dest"], RTP_PORT) for link in self.net.links for t in link.dev.tx if t["active"]}
        if addr in self.net.sap.heard or addr in sent:
            return self.net.said.emit(f"{addr[0]}:{addr[1]} is known already: it is announced or sent by a device here")
        self.net.sap.add(addr, self.new_n.value(), self.new_spp.value(), name)
        self.new_name.clear()
        self.new_addr.clear()

    def remove_stream(self, href):
        """The stream is no source any more; devices that receive it go on doing so."""
        self.net.sap.remove(parse_addr(href))
