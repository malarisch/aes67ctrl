"""A device on the network: its OCP.1 session, what it turned out to be, and the polling of its state."""
import struct
import time

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from .devices import (ONO_AES50_LINK, ONO_CLK_ACTIVE, ONO_CLK_SOURCE, ONO_DEVMGR, ONO_PTP_GM, ONO_PTP_LOCKED,
                      ONO_PTP_ROLE, ONO_ROOT, ONO_RX_BLOCK, ONO_TX_BLOCK, Box, Node)
from .oca import BASIC, BLOCK, MATRIX, MEDIA_CLOCK, OCA_PORT, STATUS, SWITCH, TEMPERATURE, Oca, level


# ------------------------------------------------------- what a device is made of
class Probe:
    """Looks at a device after connecting: the model tag, the blocks of the root block by their role, and what
    the pages need of them - how many stream slots and card channels there are, the lists of the Build block,
    and the members of all blocks this program has no page for (they get an editor each on the Device page).
    done(probe) is called once every answer is in. Without a session it describes "nothing known yet"."""

    def __init__(self, oca=None, done=None):
        self.oca, self.done = oca, done
        self.model = ""             # tag of the model GUID: "S32", "DL32", "S16", "AE67" (node)
        self.mac = ""
        self.blocks = {}            # role -> object number of the blocks in the root block
        self.count = {}             # "TX", "RX", "Inputs", "Outputs", "MADI" -> number of members of that block
        self.build = {}             # role -> list of numbers as text (Build block)
        self.build_ono = {}         # role -> object number of that list
        self.rate = 48000           # of the media clock
        self.dsp = []               # block "Processing" of a node: (object number, class, role) of its members
        self.route = []             # local routing of a node (OcaMatrix in its "Routing" block): per output
                                    # the object numbers of its crosspoints (OcaMute), one per input
        self.routes = 0             # ... and the object that tells all of them at once (OcaStringSensor "Routes":
                                    # per input the outputs it is on, hex bit masks), 0 without one
        self.usb = None             # node with a USB interface of a settable size: [object number, channels,
                                    # fewest, most] (OcaUint8Actuator "UsbChannels" of its "Routing" block)
        self.panels = []            # (role of a block, [[object number, role, class], ..]) for the Device page
        self.temps = []             # object numbers of the temperature sensors in those blocks
        self.choices = {}           # object number of an OcaSwitch -> [names of its positions, which are enabled]
        self.open = 0               # questions without an answer yet
        if oca:
            self.ask(ONO_DEVMGR, 3, 2, self.got_model)              # GetModelGUID
            self.members(ONO_ROOT, self.got_root)

    def ask(self, ono, level, index, cb):
        self.open += 1

        def answer(status, p):
            cb(status, p)
            self.open -= 1
            if not self.open:
                self.done(self)
        self.oca.call(ono, level, index, cb=answer, first=True)     # before what is polled

    def members(self, block, cb):
        """OcaBlock.GetActionObjects: cb([(object number, class), ..]), empty if the block is not there."""
        def got(status, p):
            found = []
            try:
                n = struct.unpack(">H", p[:2])[0] if status == 0 else 0
                p = p[2:]
                for _ in range(n):
                    ono, fields = struct.unpack(">IH", p[:6])
                    found.append((ono, struct.unpack(f">{fields}H", p[6:6 + 2 * fields])))
                    p = p[8 + 2 * fields:]                          # the class version follows
            except struct.error:
                pass
            cb(found)
        self.ask(block, 3, 5, got)

    def text(self, ono, level, index, cb):
        """A method that returns one string: cb(text), "" without an answer."""
        def got(status, p):
            v = Oca.decode(p, "s") if status == 0 else None
            cb(v[0] if v else "")
        self.ask(ono, level, index, got)

    def got_model(self, status, p):         # reserved, manufacturer (3), model (4)
        self.model = p[4:8].decode(errors="replace").strip() if status == 0 and len(p) >= 8 else ""

    def got_root(self, found):
        for ono, cid in found:
            if cid == BLOCK:
                self.text(ono, 1, 5, lambda role, ono=ono: self.got_block(ono, role))     # OcaRoot.GetRole

    def got_block(self, ono, role):
        self.blocks[role] = ono
        if role == "Streams":
            for name, block in (("TX", ONO_TX_BLOCK), ("RX", ONO_RX_BLOCK)):
                self.members(block, lambda found, name=name: self.count.update({name: len(found)}))
        elif role in ("Inputs", "Outputs", "MADI"):
            self.members(ono, lambda found: self.count.update({role: len(found)}))
        elif role == "Processing":          # dsp.py
            self.members(ono, lambda found: [self.text(o, 1, 5, lambda r, o=o, cid=cid: self.dsp.append((o, cid, r)))
                                             for o, cid in found])
        elif role == "Routing":             # stage box: text objects (devices.py); node: a matrix
            self.members(ono, self.got_routing)
        elif role != "Preamps":
            self.members(ono, lambda found: self.got_members(role, found))

    def got_routing(self, found):
        for ono, cid in found:
            if cid == MATRIX:
                self.ask(ono, 3, 5, self.got_matrix)
            elif cid == (1, 1, 2, 1, 12):   # OcaStringSensor
                self.text(ono, 1, 5, lambda role, ono=ono: role == "Routes" and setattr(self, "routes", ono))
            elif cid == (1, 1, 1, 1, 6):     # OcaUint8Actuator
                self.text(ono, 1, 5, lambda role, ono=ono: role == "UsbChannels" and self.ask(
                    ono, 5, 1, lambda status, p: self.got_usb(ono, Oca.decode(p, "B", 3) if status == 0 else None)))

    def got_usb(self, ono, v):
        if v:
            self.usb = [ono] + v

    def got_matrix(self, status, p):        # OcaMatrix.GetMembers: OcaList2D, per column the list of its rows
        cols = []
        try:
            n = struct.unpack(">H", p[:2])[0] if status == 0 else 0
            p = p[2:]
            for _ in range(n):
                rows = struct.unpack(">H", p[:2])[0]
                cols.append(list(struct.unpack(f">{rows}I", p[2:2 + 4 * rows])))
                p = p[2 + 4 * rows:]
        except struct.error:
            cols = []
        self.route = cols

    def got_members(self, block, found):
        items = []
        if block != "Build":                # that one is the line at the bottom of the window
            self.panels.append((block, items))
        for ono, cid in found:
            if cid == TEMPERATURE:
                self.temps.append(ono)
            if cid == MEDIA_CLOCK:          # OcaMediaClock3.GetCurrentRate: nominal rate first
                self.ask(ono, 3, 3, self.got_rate)
            if cid not in BASIC:
                continue
            item = [ono, "", cid]
            items.append(item)
            if cid == SWITCH:               # the device says what its positions are called and which can be chosen
                self.choices[ono] = [[], []]
                self.ask(ono, 4, 5, lambda status, p, ono=ono:
                         self.choices[ono].__setitem__(0, Oca.decode_list(p, "s") if status == 0 else []))
                self.ask(ono, 4, 9, lambda status, p, ono=ono:
                         self.choices[ono].__setitem__(1, Oca.decode_list(p, "?") if status == 0 else []))
            self.text(ono, 1, 5, lambda role, item=item: self.got_role(block, item, role))

    def got_role(self, block, item, role):
        item[1] = role
        if block == "Build":
            self.build_ono[role] = item[0]
            self.text(item[0], 5, 1, lambda text: self.build.update({role: text.split(",")}))
        elif role == "MACAddress":
            self.text(item[0], 5, 1, lambda text: setattr(self, "mac", text))

    def got_rate(self, status, p):
        v = Oca.decode(p, "f") if status == 0 else None
        if v and v[0] >= 8000:
            self.rate = round(v[0])


class Link(QObject):
    """One device: the session, the Box or Node it turned out to be, and what is read from it every two
    seconds. A device has one Link however many pages show it: the stage boxes take one or two sessions.

    The pages change the device through its Box / Node and through write(); a value that was written is not
    overwritten by polled ones for a moment (hold)."""
    HOLD = 1.5                          # s: ignore polled values after an own change
    changed = pyqtSignal()              # the state is another: end of a poll round, connection, own change
    rebuilt = pyqtSignal()              # dev is another object: its pages have to be built again
    said = pyqtSignal(str)              # something the user should read

    def __init__(self, sap, host="", port=OCA_PORT, label=""):
        super().__init__()
        self.sap, self.label = sap, label
        self.oca = Oca()
        self.oca.state.connect(self.on_state)
        self.state = "offline"
        self.hold = {}                  # object number -> time of the last own change
        self.name = ""                  # as the device calls itself
        self.ptp = {"role": "", "locked": False, "gm": ""}
        self.temp = {}                  # object number of a temperature sensor -> degrees, None while it has no reading
        self.clk = {"source": None, "active": None, "link": {}}     # stage box with AES50: the audio clock
        self.clk_hold = 0.0
        self.values = {}                # object number -> (value, min, max) of the plain values (Probe.panels)
        self.watched = False            # the pages of the device are shown: read everything
        self.probe = None               # of this connection
        self.ready = False              # the device has been looked at: dev is what it is
        self.polled = False             # ... and its state has been read once
        self.send_timer = QTimer(self)
        self.send_timer.setSingleShot(True)
        self.send_timer.setInterval(60)
        self.send_timer.timeout.connect(lambda: self.dev.flush())
        self.dev = Box(self, Probe())   # until the device says what it is
        if host:
            self.oca.open(host, port)

    def key(self):
        return f"{self.oca.host}:{self.oca.port}"

    def title(self):
        return self.name or self.label or self.oca.host

    def patchable(self):
        """True while the device can be part of the patch of the network: its streams and routes are known."""
        return self.ready and self.polled and self.oca.online and "Streams" in self.probe.blocks

    def on_state(self, state):
        self.state, self.ready, self.polled = state, False, False
        if state == "connected":                    # see what it is, then the first poll
            self.hold.clear()
            self.dev.dirty.clear()
            self.probe = Probe(self.oca, self.probed)
        self.changed.emit()

    def look(self):
        """The device has become another one (the size of its USB interface): see what it is again."""
        if self.oca.online:
            self.probe = Probe(self.oca, self.probed)

    def probed(self, probe):
        if probe is not self.probe:
            return
        # The node says so in its model tag; its "Routing" block holds a matrix, that of the stage box does not.
        box = probe.model != "AE67" and not probe.route and ("Routing" in probe.blocks or not probe.blocks)
        dev = (Box if box else Node)(self, probe)
        self.ready = True
        if dev.sig() != self.dev.sig() or not self.dev.probe.blocks:
            self.dev = dev
            self.values = {}
            self.rebuilt.emit()
        self.changed.emit()
        self.poll()

    # ---- device -> here
    def fresh(self, ono):
        return time.monotonic() - self.hold.get(ono, 0) > self.HOLD and ono not in self.dev.dirty

    def poll(self):
        o = self.oca
        if not o.online or not self.ready or len(o.queue) > 80:
            return
        o.get(ONO_DEVMGR, "s", lambda s: setattr(self, "name", s), level=3, index=4)
        o.get(ONO_PTP_ROLE, "s", lambda s: self.ptp.update(role=s))
        o.get(ONO_PTP_LOCKED, "?", lambda b: self.ptp.update(locked=b))
        o.get(ONO_PTP_GM, "s", lambda s: self.ptp.update(gm=s))
        for ono in self.dev.probe.temps:    # OcaSensor.GetReadingState: 1 = valid; then the reading
            valid = {}
            o.get(ono, "B", lambda state, valid=valid: valid.update(ok=state == 1), level=3, index=1)
            o.get_range(ono, "f", lambda t, _lo, _hi, ono=ono, valid=valid:
                        self.temp.update({ono: t if valid.get("ok", True) else None}), level=4)
        ports = self.dev.clock_ports() if self.watched else 0
        if ports:
            o.get(ONO_CLK_SOURCE, "B", self.got_clock_source)
            o.get(ONO_CLK_ACTIVE, "i", lambda v: self.clk.update(active=v))
            for k in range(ports):
                o.get(ONO_AES50_LINK + k, "?", lambda v, k=k: self.clk["link"].update({k: bool(v)}))
        self.dev.poll(self.watched)
        for _block, items in self.dev.probe.panels if self.watched else ():
            for ono, _role, cid in items:
                fmt, _writable, ranged = BASIC[cid]
                if cid == SWITCH:           # which positions can be chosen may follow other settings
                    o.call(ono, 4, 9, cb=lambda status, p, ono=ono: status == 0 and ono in self.dev.probe.choices
                           and self.dev.probe.choices[ono].__setitem__(1, Oca.decode_list(p, "?")))
                if ranged:
                    o.get_range(ono, fmt, lambda v, lo, hi, ono=ono: self.got_value(ono, v, lo, hi), level(cid))
                else:
                    o.get(ono, fmt, lambda v, ono=ono: self.got_value(ono, v))
        o.call(ONO_DEVMGR, 3, 4, cb=lambda _s, _p: self.round())

    def round(self):
        self.polled = True
        self.changed.emit()

    def got_value(self, ono, value, lo=None, hi=None):
        if self.fresh(ono):
            self.values[ono] = (value, lo, hi)

    def got_clock_source(self, value):
        if time.monotonic() >= self.clk_hold:
            self.clk["source"] = value

    # ---- here -> device
    def say(self, text):
        self.said.emit(f"{self.title()}: {text}")

    def refused(self, ono, status):
        if status:                                  # show the device's state again
            self.hold.pop(ono, None)
            self.say(f"the device refused the change: {STATUS.get(status, f'status {status}')} (object {ono})")
            self.poll()

    def write(self, ono, fmt, value, level=5, index=2, check=True):
        """One value to the device; polled values of that object are ignored for a moment.
        check=False: the answer is not looked at (Node.idle)."""
        self.hold[ono] = time.monotonic()
        self.oca.set(ono, fmt, value, (lambda status: self.refused(ono, status)) if check else None, level, index)

    def set_clock(self, index):
        self.clk_hold = time.monotonic() + 1.0      # a poll under way still carries the old value
        self.clk["source"] = index
        self.oca.set(ONO_CLK_SOURCE, "B", index)
