"""The two firmwares this program controls, as the classes Box and Node: what a device has, the state it is in
(polled through its Link, see link.py), the changes the pages make to it, and the pages only one of them has
(preamps, analog card). Channel numbers count from 0 in here."""
import re
import time

from PyQt6.QtCore import QSettings, QTimer
from PyQt6.QtWidgets import QCheckBox, QGridLayout, QHBoxLayout, QPushButton, QSpinBox, QVBoxLayout

from .dsp import Dsp
from .dsppage import DspPage
from .net import RTP_PORT, np
from .widgets import AMBER, CYAN, DIM, GREEN, VIOLET, Strip, label, page_widget, scrolled

GAIN_STEPS = 20
TX_CHANNELS = RX_CHANNELS = 32      # AES67 channels in the routing of the stage box
STREAM_CHANNELS = 8                 # most channels of one stream, both firmwares
OFF = 255                           # node with the audio engine: ChannelMap entry of a channel that plays nowhere

# Object numbers both firmwares have (fw/aes70_dev.c of OpenStagebox,
# soc_firmware/app/src/aes70/aes70_device.c of AES67)
ONO_DEVMGR, ONO_ROOT = 1, 100
ONO_TX_BLOCK, ONO_RX_BLOCK = 3100, 3200         # their members are the stream slots
ONO_TX = 3110               # + 10 * slot: +1 Active, +3 Destination, +4 Channels; node: +2 Name, +5 SamplesPerPacket
ONO_RX = 3210               # + 10 * slot: +1 Active, +3 Address, +4 ChannelMap, +5 OutputDelay;
                            #              node: +2 Name, +6 SamplesPerChannel
ONO_PTP_ROLE, ONO_PTP_LOCKED, ONO_PTP_GM = 4010, 4013, 4014
# stage box only
ONO_ROUTING = 1001          # + group of 8 destinations
ONO_GAIN = 2001             # + group of 8 inputs
ONO_PHANTOM = 2011
ONO_CLK_SOURCE, ONO_CLK_ACTIVE = 4030, 4031     # 0 = automatic, 1 = AES67, 2 + k = AES50 core k (active: 0 = none)
ONO_AES50_LINK = 4040                           # + AES50 core
ONO_MADI = 8100             # + 100 * port: +1 Locked, +2 Channels, +3 FrameRate, +4 Errors, +5 LockLosses, +6 SfpPresent,
                            #               +7 SfpSignal, +11 TxEnable, +12 Tx64Channels, +13 OpticalInput, +14 ClearCounters
MADI_STATE = {"locked": (1, "?"), "channels": (2, "i"), "rate": (3, "i"), "errors": (4, "i"), "losses": (5, "i"),
              "sfp": (6, "?"), "light": (7, "?")}
MADI_SWITCHES = {"tx": (11, "Transmitter on"), "tx64": (12, "64 channels (off: 56)"), "optical": (13, "Optical input (off: coaxial)")}
# node only: the channels of the analog card
ONO_IN = 1100               # + 10 * input:  +1 Gain (OcaGain, dB), +2 Mute (OcaMute), +3 Phantom
ONO_OUT = 2100              # + 10 * output: +1 Level (OcaGain, dB), +2 Mute


def numbers(text, lo, hi, count=None):
    """Numbers lo..hi separated by commas (`count` of them, if given), else None."""
    try:
        v = [int(x) for x in text.split(",") if x.strip()]
    except ValueError:
        return None
    return v if (count is None or len(v) == count) and all(lo <= x <= hi for x in v) else None


def parse_addr(text):
    """Text a.b.c.d[:port] -> (address, port), else None."""
    m = re.fullmatch(r"\s*(\d+\.\d+\.\d+\.\d+)(?::(\d+))?\s*", text or "")
    if not m or any(int(x) > 255 for x in m[1].split(".")) or not 0 < int(m[2] or RTP_PORT) < 65536:
        return None
    return m[1], int(m[2] or RTP_PORT)



def box_layout(model, core=None, fw=None, outputs=8, madi=0):
    """Channel layout of a stage box. Sources and destinations count from 0 here;
    a routing value is source + 1, 0 = off. dst: name per destination,
    None = not connected; sections: the blocks of destinations the matrix can
    fold, (title, first, count, kind) - kind is None here, see Matrix.

    The sizes are what the box reports in its Build objects: core = "Core"
    (platform, version, TDM lines in / out, AES50 ports, AES67), fw =
    "Firmware" (TX slots, RX slots, inputs, lines). Only the order of the
    blocks on the TDM lines comes from the platform (consoles/* of
    OpenAudioFPGA). Without the Build objects (older firmware) the model tag
    decides and the sizes are those of fw/model.h of OpenStagebox.

    RN300: the inputs (fw) and outputs (the members of its block "Outputs")
    are those of the card in its slot.

    Cyclone2 MADI board (platform 6): `madi` ports (the members of its block
    "MADI") of 64 channels each way, then AES67. Their inputs are the first
    sources of the matrix, as the A/D inputs of the other boxes are."""
    s16 = model.startswith(("S16", "DL16"))
    rn300 = model.startswith("RN30")
    madi_board = False
    a50, a67, lin, lout = (1 if s16 else 0), True, None, None
    tx_slots, rx_slots, inputs = (2, 4, 16) if s16 else (4, 8, 32)
    try:
        if core:
            s16 = {3: True, 4: False}.get(int(core[0]), s16)
            rn300 = int(core[0]) == 5 if core[0].isdigit() else rn300
            madi_board = core[0] == "6"
            lin, lout, a50, a67 = int(core[2]), int(core[3]), int(core[4]), core[5] == "1"
        if fw:
            tx_slots, rx_slots, inputs = int(fw[0]), int(fw[1]), int(fw[2])
            lin, lout = (min(v, int(fw[3])) if v is not None else None for v in (lin, lout))   # what the firmware routes
    except (ValueError, IndexError):
        pass
    a50_dst = [f"A50 TX {i + 1}" for i in range(48 * a50)]
    tx = [f"TX {i + 1}" for i in range(32)] if a67 else []
    rx_channels = 32
    if madi_board:  # lines 0-7 MADI 1, 8-15 MADI 2, then AES67: 8 RX, 16 TX channels
        madi = madi or 2
        dst = [f"MADI {p + 1} out {i + 1}" for p in range(madi) for i in range(64)] + tx[:16]
        sections = [(f"MADI {p + 1}", 64 * p, 64) for p in range(madi)] + [("AES67 TX", 64 * madi, 16)]
        aes50, net, rx_channels, inputs = 0, 64 * madi, 8, 0
        rn300 = s16 = False
    elif rn300 and fw and fw[3:4] == ["3"]:   # RockNet RN.300, first firmware: 8 outputs, 16 AES67 channels received
        dst, sections, aes50, net, rx_channels = [f"Out {i + 1}" for i in range(8)], [("Outputs", 0, 8)], 8, 8, 16
        s16 = False
    elif rn300:     # RockNet RN.300: lines 0-1 the card slot (16 inputs, 8 outputs at most), then AES67: 8 RX, 16 TX channels
        dst = [f"Out {i + 1}" if i < outputs else None for i in range(16)] + tx[:16]
        sections, aes50, net, rx_channels = [("Outputs", 0, min(outputs, 8)), ("AES67 TX", 16, 16)], 8, 16, 8
        s16 = False
    elif s16:       # converters and phones, AES50, AES67
        dst = ([f"D/A {i + 1}" for i in range(8)] + [f"Aux {i + 1}" for i in range(8)]
               + ["Phones L", "Phones R"] + [None] * 6)
        sections = [("D/A", 0, 8), ("Aux connector", 8, 8), ("Phones", 16, 2),
                    ("AES50 TX", 24, len(a50_dst)), ("AES67 TX", 24 + len(a50_dst), len(tx))]
        aes50, net = 24, 24 + len(a50_dst)
        dst += a50_dst + tx
    else:           # converters and UltraNet, AES67, AES50
        dst = ([f"D/A {i + 1}" for i in range(16)] + [f"P16 A {i + 1}" for i in range(8)]
               + [f"P16 B {i + 1}" for i in range(8)])
        sections = [("D/A", 0, 16), ("UltraNet", 16, 16), ("AES67 TX", 32, len(tx)), ("AES50 TX", 64, len(a50_dst))]
        aes50, net = 64, 32
        dst += (tx or [None] * 32 if a50_dst else tx) + a50_dst
    n_dst = lout * 8 if lout is not None else len(dst)
    n_src = lin * 8 if lin is not None else 1 << 16
    dst = (dst + [None] * n_dst)[:n_dst]
    return {"model": "MADI" if madi_board else "RN300" if rn300 else "S16" if s16 else "S32",
            "rx_channels": rx_channels, "inputs": min(inputs, n_src) // 8 * 8, "madi": madi if madi_board else 0,
            "aes50": aes50 if a50 and aes50 + 48 * a50 <= n_src else None, "aes50_groups": 6 * a50,
            "aes67": a67 and net + rx_channels <= n_src, "src_net": net, "dst_net": net,
            "tx_slots": tx_slots if a67 else 0, "rx_slots": rx_slots if a67 else 0, "dst": dst,
            "sections": [(t, f, min(c, n_dst - f), None) for t, f, c in sections if c and f < n_dst]}


class Device:
    """What the pages need to know about a firmware, and the state they show. The stream slots are the same
    in both (object numbers ONO_TX / ONO_RX); channel numbers count from 0 in here, `base` is the number the
    firmware gives the first one in its Channels / ChannelMap text.

    A device is also one of many in the patch of the whole network (network.py): the net_* methods say what
    it has to patch and how its streams carry that, and set streams up as plan.py decided."""
    what = "device"             # in texts: "Received by the ..."
    base = 1
    delay_fmt = "B"             # value type of OutputDelay
    named = False               # stream slots have a name and a packet size
    tx_label, tx_span = "channels", 256
    TX_FIELDS = {"active": (1, "?"), "name": (2, "s"), "dest": (3, "s"), "ch": (4, "s"), "spp": (5, "H")}
    RX_FIELDS = {"active": (1, "?"), "name": (2, "s"), "addr": (3, "s"), "ch": (4, "s"), "delay": (5, None),
                 "spc": (6, "H")}

    def __init__(self, link, probe, tx_slots, rx_slots):
        self.link, self.oca, self.probe = link, link.oca, probe
        self.tx = [{"active": False, "name": "", "dest": "", "ch": [], "spp": 48} for _ in range(tx_slots)]
        self.rx = [{"active": False, "name": "", "addr": None, "ch": [], "delay": 0, "spc": 48}
                   for _ in range(rx_slots)]
        self.dirty = set()              # object numbers to write soon (flush)
        self.strips = []                # of the inputs, while the page is shown: they have the meters

    def sig(self):
        """What the pages are built from: another one needs other pages."""
        return (type(self).__name__, self.shape(), self.probe.build, self.probe.panels, self.probe.dsp, self.probe.route,
                self.probe.usb)

    def clock_ports(self):
        return 0

    @staticmethod
    def fits(a, b):
        """Whether rows of kind a and columns of kind b of the matrix have crosspoints (Matrix.fits)."""
        return a is None or b is None or a == b

    def also(self):
        """Crosspoints besides the one source of a row that shown() gives: (row, routing value)."""
        return []

    def forget_page(self):
        """The window has dropped the pages() of this device."""
        self.strips = []

    # ---- streams
    def channels(self, text):
        return [c - self.base for c in numbers(text, self.base, 255 + self.base) or []]

    def text(self, ch):
        return ",".join(str(c + self.base) for c in ch)

    def idle(self, slot):
        """True if the answer to a write to this stream slot tells nothing, see Node."""
        return False

    def got(self, state, ono, **values):
        if self.link.fresh(ono):
            state.update(values)

    def poll_streams(self):
        o, got = self.oca, self.got
        for s, t in enumerate(self.tx):
            b = ONO_TX + 10 * s
            o.get(b + 1, "?", lambda x, t=t, b=b: got(t, b + 1, active=x))
            o.get(b + 3, "s", lambda x, t=t, b=b: got(t, b + 3, dest="" if x == "0.0.0.0" else x))
            o.get(b + 4, "s", lambda x, t=t, b=b: got(t, b + 4, ch=self.channels(x)))
            if self.named:
                o.get(b + 2, "s", lambda x, t=t, b=b: got(t, b + 2, name=x))
                o.get(b + 5, "H", lambda x, t=t, b=b: got(t, b + 5, spp=x))
        for s, r in enumerate(self.rx):
            b = ONO_RX + 10 * s
            o.get(b + 1, "?", lambda x, r=r, b=b: got(r, b + 1, active=x))
            o.get(b + 3, "s", lambda x, r=r, b=b: got(r, b + 3, addr=parse_addr(x)))
            o.get(b + 4, "s", lambda x, r=r, b=b: got(r, b + 4, ch=self.channels(x)))
            o.get(b + 5, self.delay_fmt, lambda x, r=r, b=b: got(r, b + 5, delay=x))
            if self.named:
                o.get(b + 2, "s", lambda x, r=r, b=b: got(r, b + 2, name=x))
                o.get(b + 6, "H", lambda x, r=r, b=b: got(r, b + 6, spc=x))

    def _set(self, slot, base, fields, key, value):
        if slot[key] == value:
            return
        check = key == "active" or not self.idle(slot)
        slot[key] = value
        off, fmt = fields[key]
        wire = self.text(value) if key == "ch" else f"{value[0]}:{value[1]}" if key == "addr" else value
        self.link.write(base + off, fmt or self.delay_fmt, wire, check=check)

    def set_tx(self, s, key, value):
        self._set(self.tx[s], ONO_TX + 10 * s, self.TX_FIELDS, key, value)

    def set_rx(self, s, key, value):
        self._set(self.rx[s], ONO_RX + 10 * s, self.RX_FIELDS, key, value)

    def open_rx(self, s, addr, chans, name, spp):
        """Receive a stream in a slot that is off."""
        r = self.rx[s]
        if not self.idle(r):                    # nothing of the old stream on the new channels
            self.link.write(ONO_RX + 10 * s + 1, "?", False)
            r["active"] = False
        if self.named:
            self.set_rx(s, "name", name[:31])
            self.set_rx(s, "spc", spp)
        self.set_rx(s, "addr", addr)
        self.set_rx(s, "ch", chans)
        self.set_rx(s, "delay", min(2 * spp, 255 if self.delay_fmt == "B" else 65535))  # two packet times
        r["active"] = False
        self.set_rx(s, "active", True)

    def subscribed(self):
        return {r["addr"]: s for s, r in enumerate(self.rx) if r["active"] and r["addr"]}

    def stream_name(self, r):
        """Name of a received stream: as announced, else what the device calls it, else its address."""
        info = self.link.sap.streams.get(r["addr"])
        return info["name"] if info else r["name"] or (f"{r['addr'][0]}:{r['addr'][1]}" if r["addr"] else "?")

    def traffic(self):
        """(sent, received) in bit/s, worked out from the streams that are on: L24, and per packet the headers
        of RTP, UDP, IP and Ethernet (58 bytes). A received stream is as it is announced; one that is not
        announced counts with the channels the device takes from it."""
        def bits(n, spp, rate):
            spp = spp or 48
            return rate / spp * 8 * (3 * n * spp + 58)
        rate = self.probe.rate
        sent = sum(bits(len(t["ch"]), t["spp"], rate) for t in self.tx if t["active"] and t["dest"] and t["ch"])
        received = 0
        for r in self.rx:
            if r["active"] and r["addr"]:
                info = self.link.sap.streams.get(r["addr"])
                received += bits(info["n"], info["spp"], info["rate"]) if info else bits(len(r["ch"]), r["spc"], rate)
        return sent, received

    def own(self, info):
        """True for an announced stream this device sends."""
        return info["origin"] in (self.oca.host, self.oca.ip())

    def offered(self):
        """Announced streams the device could take and does not receive yet."""
        have = self.subscribed()
        return [i for k, i in sorted(self.link.sap.streams.items(), key=lambda x: x[1]["name"])
                if k not in have and not self.refuses(i) and not self.own(i)]

    def refuses(self, info):
        """Why this device cannot receive an announced stream, "" if it can."""
        if info["enc"] != "L24" or info["rate"] != self.probe.rate:
            return f"{info['enc']}/{info['rate']} (the {self.what} takes L24/{self.probe.rate})"
        if info["n"] > STREAM_CHANNELS:
            return f"{info['n']} channels (the {self.what} takes up to {STREAM_CHANNELS} per stream)"
        return ""

    # ---- values that change in runs (sliders, drags): written once, a moment later
    def touch(self, ono):
        self.dirty.add(ono)
        self.link.hold[ono] = time.monotonic()
        if not self.link.send_timer.isActive():
            self.link.send_timer.start()

    def flush(self):
        for ono in sorted(self.dirty):
            self.dirty.discard(ono)
            self.send(ono)

    # ---- the device in the patch of the whole network. Sources and outputs have numbers of the device's
    # own choice; a stream is a list with one entry per channel.
    def send_stream(self, slot, dest, chans, spp):
        """A TX slot as it shall be; only what differs is written."""
        if self.tx[slot]["active"] and self.tx[slot]["dest"] != dest:
            self.set_tx(slot, "active", False)
        self.set_tx(slot, "dest", dest)
        if self.named:
            self.set_tx(slot, "spp", spp)
        self.set_tx(slot, "ch", chans)
        self.set_tx(slot, "active", True)

    def receive_stream(self, slot, addr, chans, name, spp):
        r = self.rx[slot]
        if r["active"] and r["addr"] == addr and len(r["ch"]) == len(chans):
            if self.named:
                self.set_rx(slot, "spc", spp)
            self.set_rx(slot, "ch", chans)          # the stream it has: only where its channels go
        else:
            self.open_rx(slot, addr, chans, name, spp)

    def sources(self):
        """The groups of matrix columns of the device's own inputs, as groups() starts with them. The Network
        page shows the same ones; there the source a column stands for is value(key) - 1."""
        return []

    def net_outs(self):
        """(output, name, title of its section of the matrix) of the outputs that can be patched."""
        return []

    def net_tx_off(self, slot):
        self.set_tx(slot, "active", False)

    def net_rx_off(self, slot):
        self.unsubscribe(slot)

    def net_playing(self):
        """The outputs something plays on, whatever it is."""
        return set()

    def net_clear(self, out):
        """Nothing plays on this output any more."""

    def net_stream(self, out, info, i, toggle):
        """Channel i of a stream from elsewhere (Sap.streams) to an output, or away from it."""

    def net_route(self, out, src):
        """An own source to an own output (only where net_info() says "local")."""

    def tidy(self):
        """Called after every change of the routing that is complete (a click, a change of the network patch)."""


class Box(Device):
    """OpenStagebox firmware (S32 / DL32 / S16): a routing matrix between the sources and destinations of the
    bitstream, with AES67 as 32 TX and 32 RX channels in it that the stream slots use; preamps in gain steps.
    Routing and preamps are text objects of eight values each."""
    what = "box"
    tx_label, tx_span = "TX channels (up to 8, e.g. 1,2,3,4)", 32

    def __init__(self, link, probe):
        self.L = box_layout(probe.model or "S32", probe.build.get("Core"), probe.build.get("Firmware"),
                            probe.count.get("Outputs", 0), probe.count.get("MADI", 0))
        super().__init__(link, probe, self.L["tx_slots"], self.L["rx_slots"])
        n = self.L["inputs"]
        self.gain, self.phantom = [0] * n, [False] * n
        # RN300: the preamps are objects per input with the gain in dB, as those of a node, not text groups of steps
        self.in_db = probe.count.get("Inputs", 0) > 0
        self.in_span = [None] * n
        self.routing = [0] * len(self.L["dst"])     # per destination: 0 = off, else source + 1
        self.loose = set()                          # RX slots a route was taken from since the last tidy()
        # output card (RN300): level and mute per output, objects as those of a node
        self.out = [{"gain": 0, "span": None, "mute": False, "strip": None} for _ in range(probe.count.get("Outputs", 0))]
        # MADI ports: state of the receiver, settings, and the widgets of the page while it is shown
        self.madi = [{"locked": False, "channels": 0, "rate": 0, "errors": 0, "losses": 0, "sfp": False, "light": False,
                      "tx": True, "tx64": True, "optical": False, "w": None} for _ in range(self.L["madi"])]
        # signal processing of the LO / MI card (AD1941): a "Processing" block as the one of a node, with fixed chains
        self.dsp = Dsp(link, probe.dsp) if probe.dsp else None

    def shape(self):
        return self.L

    def clock_ports(self):
        """AES50 cores with clock select (core version 4 and later), as the Build object says."""
        core = self.probe.build.get("Core")
        try:
            return int(core[4]) if core and int(core[1], 16) >= 0x00040000 else 0
        except (ValueError, IndexError):
            return 0

    def describe(self):
        """What bitstream and firmware were built with, as the box reports it."""
        b, parts = self.probe.build, []
        try:
            if "Core" in b:
                platform, version, lin, lout, a50, a67 = b["Core"]
                parts.append(f"bitstream: platform {platform}, core {version}, TDM lines {lin} in / {lout} out, "
                             f"{a50} AES50 port{'s' * (a50 != '1')}, {'AES67' if a67 == '1' else 'no AES67'}")
            for role, name in (("Aes67Rx", "RX"), ("Aes67Tx", "TX")):
                if role in b:
                    streams, channels, depth = b[role]
                    parts.append(f"AES67 {name}: {streams} streams, {channels} channels, buffer {depth}")
            if "Aes67Flags" in b:
                ptp_sw, _static, metering = b["Aes67Flags"]
                parts.append(("PTP in software" if ptp_sw == "1" else "PTP in the FPGA")
                             + (", metering" if metering == "1" else ""))
            if "Firmware" in b:
                tx, rx, inputs, _lines = b["Firmware"]
                parts.append(f"firmware: {tx} TX / {rx} RX slots, {inputs} inputs")
        except ValueError:                          # other number of fields than this version knows
            parts = [",".join(v) for _role, v in sorted(b.items())]
        return "   ·   ".join(parts)

    # ---- matrix
    def rows(self):
        return self.L["dst"], self.L["sections"]

    def shown(self):
        return list(self.routing)       # the matrix shows what the box routes

    def value(self, key):
        """Routing value of a matrix column, None for a stream that is not received yet."""
        if key[0] in ("ad", "madi"):
            return key[1] + 1
        if key[0] == "a50":
            return self.L["aes50"] + key[1] + 1
        if key[0] == "rx":
            return self.L["src_net"] + key[1] + 1
        return None

    def rx_of(self, value):
        """AES67 RX channel (0-based) a routing value stands for, else None."""
        c = value - self.L["src_net"] - 1
        return c if 0 <= c < self.L["rx_channels"] else None

    def sources(self):
        groups = [{"title": f"{g * 8 + 1}-{g * 8 + 8}", "section": "A/D inputs", "color": AMBER,
                   "cols": [(str(i + 1), ("ad", g * 8 + i), f"A/D {g * 8 + i + 1}") for i in range(8)]}
                  for g in range(self.L["inputs"] // 8)]
        groups += [{"title": f"{g * 8 + 1}-{g * 8 + 8}", "section": f"MADI {p + 1} in", "color": AMBER,
                    "cols": [(str(i + 1), ("madi", 64 * p + g * 8 + i), f"MADI {p + 1} in {g * 8 + i + 1}") for i in range(8)]}
                   for p in range(self.L["madi"]) for g in range(8)]
        if self.L["aes50"] is not None:
            groups += [{"title": f"{g * 8 + 1}-{g * 8 + 8}", "section": "AES50 RX", "color": GREEN,
                        "cols": [(str(i + 1), ("a50", g * 8 + i), f"AES50 RX {g * 8 + i + 1}") for i in range(8)]}
                       for g in range(self.L["aes50_groups"])]
        return groups

    def groups(self):
        routing = self.routing
        groups = self.sources()
        used = set()
        for r in self.rx:
            if not r["active"] or not r["addr"]:
                continue
            name = self.stream_name(r)
            groups.append({"title": name, "section": "AES67 received", "color": CYAN,
                           "cols": [(str(i + 1), ("rx", c), f"{name} ch {i + 1}  (RX {c + 1})") for i, c in enumerate(r["ch"])]})
            used.update(r["ch"])
        for info in self.offered():
            key = (info["group"], info["port"])
            groups.append({"title": info["name"], "section": "AES67 on the network", "color": VIOLET, "ghost": True,
                           "cols": [(str(i + 1), ("sap", key, i), f"{info['name']} ch {i + 1}  (subscribes)")
                                    for i in range(info["n"])]})
        loose = sorted({self.rx_of(v) for v in routing if self.rx_of(v) is not None} - used)
        for i in range(0, len(loose), 8):
            groups.append({"title": "no stream", "section": "AES67 RX without stream", "color": DIM, "ghost": True,
                           "cols": [(str(c + 1), ("rx", c), f"RX {c + 1} (no stream)") for c in loose[i:i + 8]]})
        return groups

    def tools(self, row):
        if not self.L["inputs"]:
            return
        btn = QPushButton("A/D → TX 1:1")
        btn.clicked.connect(lambda: ([self.set_route(self.L["dst_net"] + i, i + 1) for i in range(self.L["inputs"])],
                                     self.tidy()))
        row.addWidget(btn)

    def set_route(self, dst, value):
        if self.routing[dst] != value:
            c = self.rx_of(self.routing[dst])
            self.loose.update(s for s, r in enumerate(self.rx) if r["active"] and c in r["ch"])
            self.routing[dst] = value
            self.touch(ONO_ROUTING + dst // 8)

    def tidy(self):
        """After a change of the routing: a received stream that lost its last route with it is unsubscribed.
        A stream nothing was ever routed from (subscribed on the Streams page) stays."""
        slots, self.loose = self.loose, set()
        for s in sorted(slots):
            r = self.rx[s]
            if r["active"] and not any(self.rx_of(v) in r["ch"] for v in self.routing):
                self.link.say(f"{self.stream_name(r)} plays nowhere any more: unsubscribed")
                self.unsubscribe(s)
        self.loose.clear()

    def click(self, row, key, toggle):
        if key[0] == "sap":
            info = self.link.sap.streams.get(key[1])
            chans = self.subscribe(key[1], info["n"]) if info else None
            if not chans:
                return
            value = self.value(("rx", chans[key[2]]))
        else:
            value = self.value(key)
        self.set_route(row, 0 if toggle and self.routing[row] == value else value)

    def subscribe(self, addr, n, name="", spp=48, want=None):
        """Receive a stream in a free RX slot; returns its RX channels (0-based) or None."""
        have, routing = self.subscribed(), self.routing
        if addr in have:
            return self.rx[have[addr]]["ch"]
        slot = next((s for s, r in enumerate(self.rx) if not r["active"]), None)
        used = {c for r in self.rx if r["active"] for c in r["ch"]}
        routed = {self.rx_of(v) for v in routing}
        free = [c for c in range(self.L["rx_channels"]) if c not in used]
        free.sort(key=lambda c: c in routed)        # channels nothing listens to first
        if slot is None or len(free) < n:
            self.link.say(("no free RX slot" if slot is None else "not enough free RX channels")
                         + " – unsubscribe a stream first")
            return None
        chans = sorted(free[:n])
        for dst, v in enumerate(routing):                   # old routes of these channels would
            if self.rx_of(v) in chans:                      # play the new stream somewhere
                self.set_route(dst, 0)
        self.flush()                                        # routes off before the stream comes on
        self.open_rx(slot, addr, chans, name, spp)
        return chans

    def unsubscribe(self, slot):
        for dst, v in enumerate(self.routing):
            if self.rx_of(v) in self.rx[slot]["ch"]:
                self.set_route(dst, 0)
        self.flush()
        self.set_rx(slot, "active", False)

    def refuses(self, info):
        if not super().refuses(info) and abs(info["ptime"] - 1.0) > 0.01:
            return f"packet time {info['ptime']:g} ms (the box takes 1 ms)"
        return super().refuses(info)

    def levels(self, tx_db):
        """(level per matrix row, level per input) from the levels of the TX streams."""
        dst_net, n_in, routing = self.L["dst_net"], self.L["inputs"], self.routing
        row_db = [None] * len(self.L["dst"])
        for t, db in zip(self.tx, tx_db):
            for c, x in zip(t["ch"], db or []):
                if dst_net + c < len(row_db):
                    row_db[dst_net + c] = x
        in_db = [None] * n_in
        for row in range(dst_net, min(dst_net + 32, len(row_db))):
            src = routing[row]
            if 1 <= src <= n_in and row_db[row] is not None:
                in_db[src - 1] = max(row_db[row], in_db[src - 1] if in_db[src - 1] is not None else -120.0)
        return row_db, in_db

    # ---- preamps
    def pages(self):
        """One page for what the box has of preamps and of outputs with a level (output card of the RN300),
        one for its MADI ports."""
        madi = [("MADI", scrolled(self.madi_page()))] if self.madi else []
        madi += [("DSP", DspPage(self.dsp))] if self.dsp else []
        if not self.L["inputs"] and not self.out:
            return madi
        page = page_widget()
        v = QVBoxLayout(page)
        v.setContentsMargins(16, 16, 16, 16)
        v.setSpacing(14)
        self.strips = []
        if self.L["inputs"]:
            v.addLayout(self.preamp_grid())
        if self.out:
            v.addLayout(self.out_block())
        v.addStretch(1)
        return [("Preamps", scrolled(page))] + madi

    # ---- MADI ports
    def madi_page(self):
        page = page_widget()
        v = QVBoxLayout(page)
        v.setContentsMargins(16, 16, 16, 16)
        v.setSpacing(8)
        for p, m in enumerate(self.madi):
            v.addWidget(label(f"MADI {p + 1}", "h2"))
            w = m["w"] = {"state": label(""), "count": label("", "dim"), "sfp": label("", "dim")}
            for key in ("state", "count", "sfp"):
                v.addWidget(w[key])
            row = QHBoxLayout()
            row.setSpacing(18)
            for key, (_ono, text) in MADI_SWITCHES.items():
                box = w[key] = QCheckBox(text)
                box.clicked.connect(lambda on, p=p, key=key: self.set_madi(p, key, on))
                row.addWidget(box)
            clear = QPushButton("Clear counters")
            clear.clicked.connect(lambda _=False, p=p: self.link.write(ONO_MADI + 100 * p + 14, "?", True))
            row.addWidget(clear)
            row.addStretch(1)
            v.addLayout(row)
            v.addSpacing(14)
            self.show_madi(m)
        v.addWidget(label("The audio clock of the box is the one of PTP: a MADI device has to take its clock from the MADI "
                          "output of the box (or from the same source), else samples are repeated or left out.", "dim"))
        v.addStretch(1)
        return page

    @staticmethod
    def show_madi(m):
        w = m["w"]
        if not w:
            return
        w["state"].setText(f"receiver: locked  ·  {m['channels']} channels  ·  {m['rate']} frames/s" if m["locked"]
                           else "receiver: no signal")
        w["count"].setText(f"errors {m['errors']}  ·  lock lost {m['losses']} times")
        w["sfp"].setText("optical module: " + ("none" if not m["sfp"] else "light" if m["light"] else "no light"))
        for key in MADI_SWITCHES:
            w[key].blockSignals(True)
            w[key].setChecked(m[key])
            w[key].blockSignals(False)

    def set_madi(self, p, key, on):
        self.madi[p][key] = on
        self.link.write(ONO_MADI + 100 * p + MADI_SWITCHES[key][0], "?", on)

    def got_madi(self, m, ono, key, value):
        if self.link.fresh(ono):
            m[key] = value
            self.show_madi(m)

    def preamp_grid(self):
        g = QGridLayout()
        g.setHorizontalSpacing(6)
        g.setVerticalSpacing(14)
        for ch in range(self.L["inputs"]):
            s = Strip(ch, 0, 0, " dB") if self.in_db else Strip(ch, 0, GAIN_STEPS - 1)
            s.gain_changed.connect(self.set_gain)
            s.phantom_changed.connect(self.set_phantom)
            g.addWidget(s, ch // 16, ch % 16 + ch % 16 // 8)
            self.strips.append(s)
        g.setColumnMinimumWidth(8, 14)
        note = ("preamp gain" if self.in_db else "gain in steps 0 – 19 of the preamp (the dB value per step is not known)") \
               + "  ·  meters: peak, -60 .. 0 dBFS, for inputs routed to an active TX stream"
        if np is None:
            note += "  ·  no meters: numpy is not installed"
        g.addWidget(label(note, "dim"), 2, 0, 1, 18)
        g.setColumnStretch(18, 1)
        return g

    def out_block(self):
        v = QVBoxLayout()
        v.setSpacing(8)
        v.addWidget(label("Outputs", "h2"))
        row = QHBoxLayout()
        row.setSpacing(6)
        for ch, c in enumerate(self.out):
            s = c["strip"] = Strip(ch, 0, 0, " dBu", phantom=False, mute=True, meter=False)
            s.gain_changed.connect(self.set_out_level)
            s.mute_changed.connect(self.set_out_mute)
            row.addWidget(s)
        row.addStretch(1)
        v.addLayout(row)
        v.addWidget(label("level: full scale of the output (clip level)  ·  mute: its relay", "dim"))
        return v

    def set_out_level(self, ch, value):
        self.out[ch]["gain"] = value
        self.touch(ONO_OUT + 10 * ch + 1)

    def set_out_mute(self, ch, on):                 # OcaMuteState: 1 muted, 2 unmuted
        self.out[ch]["mute"] = on
        self.link.write(ONO_OUT + 10 * ch + 2, "B", 1 if on else 2, level=4)

    def got_out(self, c, ono, **values):
        if self.link.fresh(ono):
            c.update(values)
            if c["strip"]:
                c["strip"].show_values(c["gain"], False, c["mute"], c["span"])

    def forget_page(self):
        self.strips = []
        for c in self.out:
            c["strip"] = None
        for m in self.madi:
            m["w"] = None

    def set_gain(self, ch, value):
        self.gain[ch] = value
        self.touch(ONO_IN + 10 * ch + 1 if self.in_db else ONO_GAIN + ch // 8)

    def set_phantom(self, ch, on):
        self.phantom[ch] = on
        if self.in_db:
            self.link.write(ONO_IN + 10 * ch + 3, "?", on)
        else:
            self.touch(ONO_PHANTOM + ch // 8)

    def send(self, ono):                            # a text group of eight, or the level of an output, the gain of an input
        if ono >= ONO_OUT:
            self.link.write(ono, "f", self.out[(ono - ONO_OUT) // 10]["gain"], level=4)
            return
        if ONO_IN <= ono < ONO_GAIN:
            self.link.write(ono, "f", self.gain[(ono - ONO_IN) // 10], level=4)
            return
        if ono >= ONO_PHANTOM:
            g = ono - ONO_PHANTOM
            v = [int(x) for x in self.phantom[g * 8:g * 8 + 8]]
        elif ono >= ONO_GAIN:
            g = ono - ONO_GAIN
            v = self.gain[g * 8:g * 8 + 8]
        else:
            g = ono - ONO_ROUTING
            v = self.routing[g * 8:g * 8 + 8]
        self.link.write(ono, "s", ",".join(map(str, v)))

    # ---- device -> window
    def poll(self, pages):
        """Routing and streams; the preamps only while the pages of the device are shown."""
        o = self.oca
        for g in range(len(self.L["dst"]) // 8):
            o.get(ONO_ROUTING + g, "s", lambda s, g=g: self.got_routing(g, s))
        for ch in range(self.L["inputs"] if pages and self.in_db else 0):
            b = ONO_IN + 10 * ch
            o.get_range(b + 1, "f", lambda x, lo, hi, ch=ch, b=b:
                        self.got_input(ch, b + 1, gain=round(x), span=(round(lo), round(hi))), level=4)
            o.get(b + 3, "?", lambda x, ch=ch, b=b: self.got_input(ch, b + 3, phantom=x))
        for g in range(self.L["inputs"] // 8 if pages and not self.in_db else 0):
            o.get(ONO_GAIN + g, "s", lambda s, g=g: self.got_preamp(ONO_GAIN, g, s))
            o.get(ONO_PHANTOM + g, "s", lambda s, g=g: self.got_preamp(ONO_PHANTOM, g, s))
        for ch, c in enumerate(self.out) if pages else ():
            b = ONO_OUT + 10 * ch
            o.get_range(b + 1, "f", lambda x, lo, hi, c=c, b=b:
                        self.got_out(c, b + 1, gain=round(x), span=(round(lo), round(hi))), level=4)
            o.get(b + 2, "B", lambda x, c=c, b=b: self.got_out(c, b + 2, mute=x == 1), level=4)
        for p, m in enumerate(self.madi) if pages else ():
            for key, (k, fmt) in list(MADI_STATE.items()) + [(key, (k, "?")) for key, (k, _text) in MADI_SWITCHES.items()]:
                ono = ONO_MADI + 100 * p + k
                o.get(ono, fmt, lambda x, m=m, ono=ono, key=key: self.got_madi(m, ono, key, x))
        if pages and self.dsp:
            self.dsp.poll()
        self.poll_streams()

    def got_routing(self, group, text):
        v = numbers(text, 0, len(self.L["dst"]), 8)
        if v and self.link.fresh(ONO_ROUTING + group):
            self.routing[group * 8:group * 8 + 8] = v

    def got_input(self, ch, ono, gain=None, span=None, phantom=None):
        if not self.link.fresh(ono):
            return
        if gain is not None:
            self.gain[ch], self.in_span[ch] = gain, span
        else:
            self.phantom[ch] = bool(phantom)
        if self.strips:
            self.strips[ch].show_values(self.gain[ch], self.phantom[ch], span=self.in_span[ch])

    def got_preamp(self, base, group, text):
        v = numbers(text, 0, GAIN_STEPS - 1 if base == ONO_GAIN else 1, 8)
        if not v or not self.link.fresh(base + group):
            return
        for i, x in enumerate(v):
            ch = group * 8 + i
            if base == ONO_GAIN:
                self.gain[ch] = x
            else:
                self.phantom[ch] = bool(x)
            if self.strips:
                self.strips[ch].show_values(self.gain[ch], self.phantom[ch])

    # ---- in the patch of the whole network: the A/D inputs and AES50 channels are the sources, every
    # destination but the AES67 TX channels an output
    def phys(self, value):
        """The source a routing value stands for, None if that is none of the box's own inputs."""
        L, s = self.L, value - 1
        own = 0 <= s < max(L["inputs"], 64 * L["madi"]) or (L["aes50"] is not None and L["aes50"] <= s < L["aes50"] + 8 * L["aes50_groups"])
        return s if own else None

    def net_outs(self):
        L = self.L
        return [(first + k, L["dst"][first + k], title) for title, first, count, _kind in L["sections"]
                if title != "AES67 TX" for k in range(count) if L["dst"][first + k]]

    def net_info(self):
        """For plan.py. A TX stream carries the sources its TX channels are routed from, a received stream
        plays where its RX channels are routed to."""
        L, rt = self.L, self.routing
        net, outs = L["dst_net"], [o for o, _name, _title in self.net_outs()]
        tx = [{"dest": t["dest"], "spp": 48,
               "src": [self.phys(rt[net + c]) if net + c < len(rt) else None for c in t["ch"]]}
              if t["active"] and t["dest"] and t["ch"] else None for t in self.tx]
        rx = [{"addr": r["addr"], "ids": list(r["ch"]),
               "feeds": [[o for o in outs if rt[o] == L["src_net"] + c + 1] for c in r["ch"]]}
              if r["active"] and r["addr"] and r["ch"] else None for r in self.rx]
        routes = {o: self.phys(rt[o]) for o in outs if self.phys(rt[o]) is not None}
        return {"drop": True, "fan": True, "local": True, "spp": 48, "rx_channels": self.L["rx_channels"],
                "tx": tx, "rx": rx, "routes": routes}

    def net_tx(self, slot, dest, entries, spp):
        """entries: (source, where it was in the stream so far or None) per channel. A channel that stays
        keeps its TX channel; a new one takes a TX channel that has the source already, else a free one."""
        net, rt, t = self.L["dst_net"], self.routing, self.tx[slot]
        old = t["ch"] if t["active"] else []
        chans = [old[pos] if pos is not None and pos < len(old) else None for _src, pos in entries]
        busy = {c for s, x in enumerate(self.tx) if x["active"] and s != slot for c in x["ch"]}
        for i, (src, _pos) in enumerate(entries):
            if chans[i] is not None:
                continue
            here = [c for c in range(TX_CHANNELS) if net + c < len(rt)]
            spare = sorted((c for c in here if c not in busy and c not in chans), key=lambda c: rt[net + c] != 0)
            pick = [c for c in here if rt[net + c] == src + 1 and c not in chans] or spare
            if not pick:
                return self.link.say("no TX channel is free for the stream")
            chans[i] = pick[0]
            self.set_route(net + pick[0], src + 1)
        self.flush()                                # the routes before the stream
        self.send_stream(slot, dest, chans, spp)

    def net_rx(self, slot, addr, entries, spp, name):
        """entries: (outputs that play the channel, where it was in the map so far or None) per channel of
        the stream. A channel that stays keeps its RX channel. Channels nothing plays get RX channels too
        while half of them are free, then they share one (plan.py counts on that); one of those that is to
        play now gets an RX channel of its own, else it would play what it shares the channel with."""
        r = self.rx[slot]
        old = r["ch"] if r["active"] else []
        same = r["active"] and r["addr"] == addr
        chans = [old[pos] if same and pos is not None and pos < len(old) else None for _outs, pos in entries]
        chans = [None if outs and chans.count(c) > 1 else c for (outs, _pos), c in zip(entries, chans)]
        taken = {c for s, x in enumerate(self.rx) if x["active"] and s != slot for c in x["ch"]} | set(chans)
        routed = {self.rx_of(v) for v in self.routing}
        free = sorted((c for c in range(self.L["rx_channels"]) if c not in taken), key=lambda c: c in routed)
        fresh = set()
        for wanted in (True, False):
            for i, (outs, _pos) in enumerate(entries):
                if chans[i] is not None or bool(outs) != wanted:
                    continue
                idle = [c for c, (o, _p) in zip(chans, entries) if c is not None and not o]
                if free and (wanted or not idle or len(free) > self.L["rx_channels"] // 2):
                    chans[i] = free.pop(0)
                    fresh.add(chans[i])
                elif not wanted and idle:
                    chans[i] = idle[-1]
                else:
                    return self.link.say("not enough free RX channels – unsubscribe a stream on the box first")
        target = {out: self.L["src_net"] + c + 1 for (outs, _pos), c in zip(entries, chans) for out in outs}
        stale = (set(old) - set(chans)) | fresh     # what was routed from these would play the new stream
        for dst, v in enumerate(self.routing):
            if self.rx_of(v) in stale and dst not in target:
                self.set_route(dst, 0)
        self.flush()
        self.receive_stream(slot, addr, chans, name, spp)
        for out, value in target.items():
            self.set_route(out, value)

    def net_playing(self):
        return {out for out, _name, _title in self.net_outs() if self.routing[out]}

    def net_clear(self, out):
        self.set_route(out, 0)

    def net_stream(self, out, info, i, toggle):
        """The stream is subscribed for its first output, and dropped when its last one is taken away."""
        addr = (info["group"], info["port"])
        slot = self.subscribed().get(addr)
        ch = self.rx[slot]["ch"] if slot is not None else []
        if i < len(ch) and self.routing[out] == self.value(("rx", ch[i])):
            if toggle:
                self.set_route(out, 0)
                if not any(self.rx_of(v) in ch for v in self.routing):
                    self.unsubscribe(slot)
            return
        ch = self.subscribe(addr, info["n"], info["name"], info["spp"])
        if ch and i < len(ch):
            self.set_route(out, self.value(("rx", ch[i])))

    def net_route(self, out, src):
        self.set_route(out, src + 1)


class Node(Device):
    """Zephyr firmware of the AES67 project. It has no routing matrix: a TX stream names the inputs of the
    AES67 core it sends (Channels), a received stream the outputs it plays on (ChannelMap), both counted
    from 0. The matrix shows exactly that: the outputs and the channels of the TX streams are its rows.

    With an analog card the device has objects per input (gain in dB, mute, 48 V) and per output (level, mute).

    The number of channels of the AES67 core is what the Build block says (Aes67Tx / Aes67Rx, as in the stage
    box). Firmware before 2026-12 has no such block: there the numbers are set on the Routing page and kept
    per device.

    Firmware before 2026-12 answers ParameterError to every write to a stream slot that is off, though it
    stores the value; those answers are not looked at (idle()).

    The firmware with the software audio engine (ESP32-S31) names its channels (InputNames / OutputNames of
    the Build block: "ADC 1", "USB 1", ...) and has a local routing matrix, block "Routing" with an OcaMatrix
    of one OcaMute per crosspoint: an input straight on an output, added to what streams play there. Those
    are the crosspoints of the inputs with the outputs; several in a row are possible."""
    what = "node"
    base = 0
    delay_fmt = "H"
    named = True
    tx_label = "inputs (up to 8, e.g. 1,2)"
    MOST = 64                           # rows / columns the matrix grows to on its own

    def __init__(self, link, probe):
        super().__init__(link, probe, probe.count.get("TX", 8), probe.count.get("RX", 8))
        self.inp = [{"gain": 0, "span": None, "mute": False, "phantom": False, "strip": None}
                    for _ in range(probe.count.get("Inputs", 0))]
        self.out = [{"gain": 0, "span": None, "mute": False, "strip": None}
                    for _ in range(probe.count.get("Outputs", 0))]
        self.dsp = Dsp(link, probe.dsp) if probe.dsp else None      # the firmware with the audio engine has it
        self.names = [probe.build.get("InputNames", []), probe.build.get("OutputNames", [])]
        self.relook = False             # the names are other ones: the device is being looked at again
        self.route = probe.route        # [output][input] -> object number of the crosspoint, [] without the matrix
        self.local = set()              # (input, output) routed locally
        self.outs = 0                   # output rows of the matrix as it is shown
        self.out_rows = []              # row -> output: an output that is not there has no row
        self.tx_row = []                # row - outs -> (TX slot, channel of the stream)
        self.store = f"channels/{probe.mac or link.oca.host}"
        try:
            self.size, self.sized = [int(probe.build["Aes67Tx"][1]), int(probe.build["Aes67Rx"][1])], True
            # A firmware that names its channels has exactly those (the Bluetooth ones come and go with the
            # feature), whatever it reports as the size of the AES67 core.
            self.size = [len(n) if n else s for n, s in zip(self.names, self.size)]
        except (KeyError, ValueError, IndexError):
            saved = numbers(str(QSettings("OpenMixerProject", "aes67ctrl").value(self.store) or ""), 1, self.MOST, 2)
            self.size, self.sized = saved or [len(self.inp) or 8, len(self.out) or 8], False

    def shape(self):
        return len(self.tx), len(self.rx), len(self.inp), len(self.out), self.sized

    def describe(self):
        card = " and ".join(f"{len(c)} {name}" for c, name in ((self.inp, "inputs"), (self.out, "outputs")) if c)
        named = [", ".join(x for x in n if x) for n in self.names]
        count = [sum(1 for x in n if x) if n else s for n, s in zip(self.names, self.size)]
        return "   ·   ".join([f"AES67 node, Zephyr firmware: {len(self.tx)} TX / {len(self.rx)} RX slots",
                               f"inputs {named[0]}  ·  outputs {named[1]}" if all(named) else
                               f"analog card with {card}" if card else "no analog card",
                               f"AES67 core: {count[0]} inputs, {count[1]} outputs" if self.sized
                               else "the firmware does not report the channels of its AES67 core"]
                              + (["local routing"] if self.route else []))

    def in_name(self, c):
        return (self.names[0][c] or f"In {c + 1} (not there)") if c < len(self.names[0]) else f"In {c + 1}"

    def out_name(self, o):
        return (self.names[1][o] or f"Out {o + 1} (not there)") if o < len(self.names[1]) else f"Out {o + 1}"

    def fits(self, a, b):
        """Outputs take stream channels, TX streams take inputs - and with the local routing an output takes
        inputs too."""
        return a is None or b is None or a == b or bool(self.route and a == "out" and b == "tx")

    def also(self):
        return [(self.out_rows.index(o), i + 1) for i, o in sorted(self.local) if o in self.out_rows]

    def idle(self, slot):
        return not slot["active"]

    def refuses(self, info):
        if not super().refuses(info) and not 1 <= info["spp"] <= 255:
            return f"packets of {info['spp']} samples (the node takes up to 255)"
        return super().refuses(info)

    # ---- matrix
    def n_in(self):                     # what is in use is shown, whatever the size says
        return min(self.MOST, max([self.size[0]] + [c + 1 for t in self.tx for c in t["ch"]]))

    def n_out(self):
        return min(self.MOST, max([self.size[1]] + [c + 1 for r in self.rx if r["active"] for c in r["ch"] if c != OFF]))

    def there(self, k, c):
        """Input (k = 0) or output (1) c is there. A firmware that names its channels has exactly those, and
        leaves the name of one that is not there empty: the USB channels the computer does not see, counted
        because the Bluetooth ones behind them keep their numbers."""
        return not self.names[k] or (c < len(self.names[k]) and self.names[k][c] != "")

    def ins(self):
        """The inputs shown: those that are there, and what a TX stream or a local route names anyway."""
        used = {c for t in self.tx for c in t["ch"]} | {i for i, _o in self.local}
        return [c for c in range(self.n_in()) if self.there(0, c) or c in used]

    def outputs(self):
        used = {c for r in self.rx if r["active"] for c in r["ch"]} | {o for _i, o in self.local}
        return [o for o in range(self.n_out()) if self.there(1, o) or o in used]

    def rows(self):
        """The outputs, then for every TX slot its channels and one free row for the next."""
        self.out_rows = self.outputs()
        self.outs = len(self.out_rows)
        dst = [self.out_name(o) for o in self.out_rows]
        sections = [("Outputs", 0, self.outs, "out")]
        self.tx_row = []
        for s, t in enumerate(self.tx):
            n = min(len(t["ch"]) + 1, STREAM_CHANNELS)
            sections.append((f"TX {s + 1}", len(dst), n, "tx"))
            dst += [f"TX {s + 1} ch {k + 1}" for k in range(n)]
            self.tx_row += [(s, k) for k in range(n)]
        return dst, sections

    def value(self, key):
        if key[0] == "in":
            return key[1] + 1
        if key[0] == "rx":
            return 1000 + STREAM_CHANNELS * key[1] + key[2]
        return None

    def shown(self):
        """The streams as the matrix shows them (rows as of the last rows())."""
        routing = [0] * (self.outs + len(self.tx_row))
        for s, r in enumerate(self.rx):
            for i, o in enumerate(r["ch"] if r["active"] else []):
                if o in self.out_rows:
                    routing[self.out_rows.index(o)] = self.value(("rx", s, i))
        for row, (s, k) in enumerate(self.tx_row):
            ch = self.tx[s]["ch"]
            routing[self.outs + row] = ch[k] + 1 if k < len(ch) else 0
        return routing

    def in_groups(self):
        """The inputs in groups of up to eight: (title, [(label of the column, input), ..]). Named inputs
        ("USB 3") go by their kind - "ADC", "USB 1-8", "USB 9-12", "BT" - and have their number in it,
        the others are counted through. One that is not there but named by a TX stream or a route (ins())
        stands under "not there" with its number."""
        runs = []                       # [kind or None, [(label, input), ..]] of neighbours of one kind
        for c in self.ins():
            m = re.fullmatch(r"(.*\S)\s+(\d+)", self.names[0][c]) if c < len(self.names[0]) else None
            kind, text = (m.group(1), m.group(2)) if m else ("not there" if not self.there(0, c) else None, str(c + 1))
            if not runs or runs[-1][0] != kind:
                runs.append([kind, []])
            runs[-1][1].append((text, c))
        found = []
        for kind, cols in runs:
            for g in range(0, len(cols), 8):
                part = cols[g:g + 8]
                span = part[0][0] if len(part) == 1 else f"{part[0][0]}-{part[-1][0]}"
                found.append((span if kind is None else kind if len(cols) <= 8 else f"{kind} {span}", part))
        return found

    def sources(self):
        return [{"title": title, "section": "Inputs", "color": AMBER, "kind": "tx",
                 "cols": [(text, ("in", c), self.in_name(c)) for text, c in cols]}
                for title, cols in self.in_groups()]

    def groups(self):
        groups = self.sources()
        for s, r in enumerate(self.rx):
            if not r["active"] or not r["addr"]:
                continue
            name = self.stream_name(r)
            groups.append({"title": name, "section": "AES67 received", "color": CYAN, "kind": "out",
                           "cols": [(str(i + 1), ("rx", s, i), f"{name} ch {i + 1}") for i in range(len(r["ch"]))]})
        for info in self.offered():
            key = (info["group"], info["port"])
            groups.append({"title": info["name"], "section": "AES67 on the network", "color": VIOLET, "ghost": True,
                           "kind": "out", "cols": [(str(i + 1), ("sap", key, i), f"{info['name']} ch {i + 1}  (subscribes)")
                                                   for i in range(info["n"])]})
        return groups

    def tools(self, row):
        if self.probe.usb:
            ono, now, lo, hi = self.probe.usb
            row.addWidget(label("USB channels", "dim"))
            w = QSpinBox()
            w.setRange(lo, hi)
            w.setValue(now)
            w.setKeyboardTracking(False)
            w.setToolTip("Channels of the USB audio interface, each way. A change takes the device off the USB "
                         "bus for a moment: the computer sees an interface of the other size, and what plays "
                         "or records over USB stops.")
            w.valueChanged.connect(lambda v: self.set_usb(ono, v))
            row.addWidget(w)
        if self.sized:
            return
        row.addWidget(label("channels of the AES67 core:   inputs", "dim"))
        spins = []
        for i, text in enumerate(("outputs", "")):
            w = QSpinBox()
            w.setRange(1, self.MOST)
            w.setValue(self.size[i])
            w.setKeyboardTracking(False)
            w.setToolTip("This firmware does not report how many channels its AES67 core has. Kept per device.")
            w.valueChanged.connect(lambda _v: self.resize(spins))
            spins.append(w)
            row.addWidget(w)
            if text:
                row.addWidget(label(text, "dim"))

    def set_usb(self, ono, channels):
        """The device has other inputs and outputs after this: look at it again once it is back."""
        self.link.write(ono, "B", channels)
        QTimer.singleShot(1500, self.link.look)

    def resize(self, spins):
        self.size = [w.value() for w in spins]
        QSettings("OpenMixerProject", "aes67ctrl").setValue(self.store, f"{self.size[0]},{self.size[1]}")
        self.link.changed.emit()

    def click(self, row, key, toggle):
        if row < self.outs:
            row = self.out_rows[row]                # the output
            if key[0] == "rx":
                self.move(key[1], key[2], row, toggle)
            elif key[0] == "sap":
                info = self.link.sap.streams.get(key[1])
                if info:
                    self.subscribe(key[1], info["n"], info["name"], info["spp"], want=(key[2], row))
            elif key[0] == "in":
                self.set_local(key[1], row, toggle)
            return
        s, k = self.tx_row[row - self.outs]         # an input for channel k of TX stream s
        ch = list(self.tx[s]["ch"])
        if k == len(ch):
            ch.append(key[1])
        elif ch[k] != key[1]:
            ch[k] = key[1]
        elif not toggle:
            return
        elif k < len(ch) - 1:                       # the channels of a stream have no gaps
            return self.link.say("only the last channel of a TX stream can be taken out")
        elif k == 0 and self.tx[s]["active"]:
            return self.link.say("a running TX stream needs a channel – switch it off on the Streams page")
        else:
            ch.pop()
        self.set_tx(s, "ch", ch)

    def set_local(self, inp, out, toggle):
        """Local route input -> output: a click flips it, a drag only sets."""
        ono = self.route[out][inp] if out < len(self.route) and inp < len(self.route[out]) else 0
        on = (inp, out) in self.local
        if not ono or (on and not toggle):
            return
        self.local.symmetric_difference_update({(inp, out)})
        self.link.write(ono, "B", 1 if on else 2, level=4)     # OcaMuteState: 1 muted, 2 unmuted = routed
        self.link.changed.emit()

    def got_routes(self, text):
        """Per input the outputs it is on, hex bit masks."""
        try:
            masks = [int(m, 16) for m in text.split(",")]
        except ValueError:
            return
        for out, col in enumerate(self.route):
            for inp, ono in enumerate(col):
                if ono and inp < len(masks):
                    self.got_local(ono, inp, out, 2 if masks[inp] >> out & 1 else 1)

    def got_local(self, ono, inp, out, state):
        if self.link.fresh(ono):
            (self.local.add if state == 2 else self.local.discard)((inp, out))

    def move(self, slot, i, out, toggle):
        """Channel i of a received stream to an output; what played there goes to the output it leaves.
        A click where it plays takes it away, if the node can leave a channel out (audio engine); a stream
        of which nothing plays any more is unsubscribed."""
        old = self.rx[slot]["ch"][i]
        maps = {slot: list(self.rx[slot]["ch"])}
        if old != out:
            for s, r in enumerate(self.rx):
                if r["active"] and out in r["ch"]:
                    m = maps.setdefault(s, list(r["ch"]))
                    m[:] = [old if c == out else c for c in m]
            maps[slot][i] = out
        elif not toggle:
            return
        elif self.route or len(maps[slot]) == 1:
            maps[slot][i] = OFF
        else:
            return self.link.say("this node plays every channel of a stream it receives – click another output "
                                 "to move this one, or unsubscribe the stream on the Streams page")
        for s, m in maps.items():
            if all(c == OFF for c in m):
                self.link.say(f"{self.stream_name(self.rx[s])} plays nowhere any more: unsubscribed")
                self.unsubscribe(s)
            else:
                self.set_rx(s, "ch", m)

    def subscribe(self, addr, n, name="", spp=48, want=None):
        """Receive a stream in a free RX slot on free outputs; returns the outputs or None.
        want = (channel of the stream, output): where the stream was clicked in the matrix."""
        have = self.subscribed()
        if addr in have:
            return self.rx[have[addr]]["ch"]
        slot = next((s for s, r in enumerate(self.rx) if not r["active"]), None)
        used = {c for r in self.rx if r["active"] for c in r["ch"]}
        free = [o for o in range(self.n_out()) if o not in used and self.there(1, o)]
        if self.route:                              # the audio engine leaves out what has no output
            free += [OFF] * n
        if slot is None or len(free) < n:
            self.link.say(("no free RX slot" if slot is None else
                          f"the stream has {n} channels, {len(free)} outputs are free") + " – unsubscribe a stream first")
            return None
        chans = free[:n]
        if want:                                    # the stream as a run through the clicked crosspoint,
            run = [want[1] - want[0] + j for j in range(n)]
            if all(o != OFF and o in free for o in run):
                chans = run
            elif want[1] in free:                   # or at least that channel there
                chans = [o for o in free if o != want[1]][:n - 1]
                chans.insert(want[0], want[1])
        self.open_rx(slot, addr, chans, name, spp)
        return chans

    def unsubscribe(self, slot):
        self.set_rx(slot, "active", False)

    def levels(self, tx_db):
        row_db = [None] * (self.outs + len(self.tx_row))
        in_db = [None] * len(self.inp)
        for row, (s, k) in enumerate(self.tx_row):
            db, ch = tx_db[s], self.tx[s]["ch"]
            if db and k < len(db) and k < len(ch):
                row_db[self.outs + row] = db[k]
                if ch[k] < len(in_db):
                    in_db[ch[k]] = max(db[k], in_db[ch[k]] if in_db[ch[k]] is not None else -120.0)
        return row_db, in_db

    def pages(self):
        return (self.card_page() if self.inp or self.out else []) + ([("DSP", DspPage(self.dsp))] if self.dsp else [])

    # ---- analog card
    def card_page(self):
        page = page_widget()
        v = QVBoxLayout(page)
        v.setContentsMargins(16, 6, 16, 16)
        v.setSpacing(8)
        self.strips = []
        for title, chans, base in (("Inputs", self.inp, ONO_IN), ("Outputs", self.out, ONO_OUT)):
            if not chans:
                continue
            v.addWidget(label(title, "h2"))
            row = QHBoxLayout()
            row.setSpacing(6)
            for ch, c in enumerate(chans):
                s = c["strip"] = Strip(ch, 0, 0, " dB", phantom="phantom" in c, mute=True, meter=base == ONO_IN)
                s.gain_changed.connect(lambda ch, x, chans=chans, base=base: self.set_gain(chans, base, ch, x))
                s.mute_changed.connect(lambda ch, on, chans=chans, base=base: self.switch(chans, base, ch, "mute", on))
                s.phantom_changed.connect(lambda ch, on, chans=chans, base=base: self.switch(chans, base, ch, "phantom", on))
                if ch and ch % 8 == 0:
                    row.addSpacing(14)
                row.addWidget(s)
                if base == ONO_IN:
                    self.strips.append(s)
            row.addStretch(1)
            v.addLayout(row)
        note = "inputs: preamp gain  ·  outputs: clip level  ·  meters: peak, -60 .. 0 dBFS, for inputs sent in an active TX stream"
        if np is None:
            note += "  ·  no meters: numpy is not installed"
        v.addWidget(label(note, "dim"))
        v.addStretch(1)
        return [("Card", scrolled(page))]

    def set_gain(self, chans, base, ch, value):
        chans[ch]["gain"] = value
        self.touch(base + 10 * ch + 1)

    def switch(self, chans, base, ch, key, on):
        chans[ch][key] = on
        if key == "mute":                           # OcaMuteState: 1 muted, 2 unmuted
            self.link.write(base + 10 * ch + 2, "B", 1 if on else 2, level=4)
        else:
            self.link.write(base + 10 * ch + 3, "?", on)

    def send(self, ono):                            # a gain
        chans, base = (self.inp, ONO_IN) if ono < ONO_OUT else (self.out, ONO_OUT)
        self.link.write(ono, "f", chans[(ono - base) // 10]["gain"], level=4)

    def forget_page(self):
        self.strips = []
        for c in self.inp + self.out:
            c["strip"] = None

    def poll(self, pages):
        """The streams; the card and the processing only while the pages of the device are shown."""
        o = self.oca
        if pages and self.dsp:
            self.dsp.poll()
        if pages and self.route and self.probe.routes:      # all crosspoints in one answer
            o.get(self.probe.routes, "s", self.got_routes)
        for out, col in enumerate(self.route) if pages and not self.probe.routes else ():
            for inp, ono in enumerate(col):
                if ono:
                    o.get(ono, "B", lambda x, ono=ono, inp=inp, out=out: self.got_local(ono, inp, out, x), level=4)
        for chans, base in ((self.inp, ONO_IN), (self.out, ONO_OUT)) if pages else ():
            for ch, c in enumerate(chans):
                b = base + 10 * ch
                o.get_range(b + 1, "f", lambda x, lo, hi, c=c, b=b:
                            self.got_card(c, b + 1, gain=round(x), span=(round(lo), round(hi))), level=4)
                o.get(b + 2, "B", lambda x, c=c, b=b: self.got_card(c, b + 2, mute=x == 1), level=4)
                if "phantom" in c:
                    o.get(b + 3, "?", lambda x, c=c, b=b: self.got_card(c, b + 3, phantom=x))
        for k, role in enumerate(("InputNames", "OutputNames")):    # channels come and go (USB size, Bluetooth),
            ono = getattr(self.probe, "build_ono", {}).get(role)    # also when set elsewhere: look again then
            if ono and self.names[k]:
                o.get(ono, "s", lambda text, k=k: self.got_names(k, text))
        self.poll_streams()

    def got_names(self, k, text):
        if text and text.split(",") != self.names[k] and not self.relook:
            self.relook = True
            QTimer.singleShot(300, self.link.look)
            QTimer.singleShot(5000, lambda: setattr(self, "relook", False))

    def got_card(self, c, ono, **values):
        if self.link.fresh(ono):
            c.update(values)
            if c["strip"]:
                c["strip"].show_values(c["gain"], c.get("phantom", False), c["mute"], c["span"])

    # ---- in the patch of the whole network: the inputs and outputs of the AES67 core
    def net_outs(self):
        return [(o, self.out_name(o), "Outputs") for o in self.outputs()]

    def net_info(self):
        """For plan.py. A channel of a received stream plays on one output, never on two; only the node
        with the audio engine can leave one out."""
        tx = [{"dest": t["dest"], "spp": t["spp"], "src": list(t["ch"])}
              if t["active"] and t["dest"] and t["ch"] else None for t in self.tx]
        rx = [{"addr": r["addr"], "feeds": [[o] if o != OFF else [] for o in r["ch"]]}
              if r["active"] and r["addr"] and r["ch"] else None for r in self.rx]
        # the patch has one source per output: of several local routes to one the first input
        routes = {out: inp for inp, out in sorted(self.local, reverse=True)}
        return {"drop": bool(self.route), "fan": False, "local": bool(self.route), "spp": None, "rx_channels": None,
                "tx": tx, "rx": rx, "routes": routes}

    def net_playing(self):
        return {out for r in self.rx if r["active"] for out in r["ch"] if out != OFF} | {out for _inp, out in self.local}

    def net_route(self, out, src):
        """The local route to an output, in place of the ones it has."""
        self.net_clear(out)
        self.set_local(src, out, False)

    def net_clear(self, out):
        for inp, o in sorted(self.local):
            if o == out:
                self.set_local(inp, out, True)

    def net_stream(self, out, info, i, toggle):
        """A stream that is not received yet is subscribed: the clicked channel on this output, the others
        on free ones (without the audio engine the node cannot leave one out). A click on a channel that
        plays elsewhere moves it here, one where it plays takes it away (move())."""
        slot = self.subscribed().get((info["group"], info["port"]))
        if slot is None:
            self.subscribe((info["group"], info["port"]), info["n"], info["name"], info["spp"], want=(i, out))
        elif i >= len(self.rx[slot]["ch"]):
            self.link.say("the stream is received with fewer channels than it has")
        else:
            self.move(slot, i, out, toggle)

    def net_tx(self, slot, dest, entries, spp):
        self.send_stream(slot, dest, [src for src, _pos in entries], spp)

    def net_rx(self, slot, addr, entries, spp, name):
        self.receive_stream(slot, addr, [outs[0] if outs else OFF for outs, _pos in entries], name, spp)
