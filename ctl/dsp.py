"""The signal processing of a node (block "Processing" of the Zephyr firmware, soc_firmware/docs/aes70-control.md):
what its strips hold, the changes to it, and the frequency response of a chain. The page is in dsppage.py.

A strip is an AES70 block whose members are the elements of its chain, in the order of the signal. The
members are standard actuators; an element here is a dict:

  ono, cid    object number and class
  on          OcaWorker.Enabled (the inverse of bypass)
  v           {property: value}, span {property: (min, max)} as the device reports them
  taps, most  FIR: the coefficients, and how many there may be

Times are seconds on the wire and milliseconds in here."""
import cmath
import math
import struct
import time

from PyQt6.QtCore import QTimer

from .oca import BLOCK, STATUS

GAIN, MUTE, POLARITY, DELAY = (1, 1, 1, 5), (1, 1, 1, 2), (1, 1, 1, 3), (1, 1, 1, 7)
CLASSIC, PARAM, FIR, DYN, GROUP = (1, 1, 1, 9), (1, 1, 1, 10), (1, 1, 1, 12), (1, 1, 1, 14), (1, 2, 22)

# class -> property -> (index of its Get at level 4 (Set is the next), value type, Get also gives min and max,
# factor from the wire to here). Types: f float32, B uint8, H uint16, d OcaDBr (value and reference).
PROPS = {
    GAIN: {"gain": (1, "f", True, 1)},
    MUTE: {"state": (1, "B", False, 1)},            # 1 muted, 2 unmuted
    POLARITY: {"state": (1, "B", False, 1)},        # 1 as it is, 2 inverted
    DELAY: {"time": (1, "f", True, 1000)},
    CLASSIC: {"freq": (1, "f", True, 1), "passband": (3, "B", False, 1),        # 1 high pass, 2 low pass
              "shape": (5, "B", False, 1), "order": (7, "H", True, 1)},         # 1 Butterworth, 4 Linkwitz-Riley
    PARAM: {"freq": (1, "f", True, 1), "shape": (3, "B", False, 1),             # 1 bell, 2 low shelf, 3 high shelf
            "q": (5, "f", True, 1), "gain": (7, "f", True, 1)},
    DYN: {"function": (3, "B", False, 1), "ratio": (5, "f", True, 1),           # 1 compressor, 2 limiter
          "threshold": (7, "d", True, 1), "attack": (13, "f", True, 1000), "release": (15, "f", True, 1000)},
    FIR: {},
}
RETYPES = {"passband", "shape", "function"}         # writing these changes what the other properties are
SLOPES = [("Butterworth 6 dB", 1, 1), ("Butterworth 12 dB", 1, 2), ("Butterworth 18 dB", 1, 3),
          ("Butterworth 24 dB", 1, 4), ("Linkwitz-Riley 12 dB", 4, 2), ("Linkwitz-Riley 24 dB", 4, 4),
          ("Linkwitz-Riley 48 dB", 4, 8)]      # name (dB per octave), OcaClassicalFilterShape, order

# What can be put into a chain: name, class, properties to set right after (the class starts as the first of its kinds)
KINDS = [("Gain", GAIN, {}), ("Mute", MUTE, {}), ("Polarity", POLARITY, {}), None,
         ("High pass", CLASSIC, {}), ("Low pass", CLASSIC, {"passband": 2}), None,
         ("Bell", PARAM, {}), ("Low shelf", PARAM, {"shape": 2}), ("High shelf", PARAM, {"shape": 3}), None,
         ("Compressor", DYN, {}), ("Limiter", DYN, {"function": 2}), None,
         ("FIR filter", FIR, {}), ("Delay", DELAY, {})]


def title(el):
    """What an element is, in words."""
    cid, v = el["cid"], el["v"]
    if cid == CLASSIC:
        return "Low pass" if v.get("passband") == 2 else "High pass"
    if cid == PARAM:
        return {2: "Low shelf", 3: "High shelf"}.get(v.get("shape"), "Bell")
    if cid == DYN:
        return "Limiter" if v.get("function") == 2 else "Compressor"
    return {GAIN: "Gain", MUTE: "Mute", POLARITY: "Polarity", DELAY: "Delay", FIR: "FIR filter"}.get(cid, "?")


# ------------------------------------------------------------ frequency response
def section(s, k, m0, m1, m2):
    """Second order section of the firmware (audio_dsp.c, bq_set): input, band pass and low pass mixed. s is the
    frequency over the one of the section, as the firmware warps it."""
    d = s * s + k * s + 1
    return m0 + m1 * s / d + m2 / d


def pass_sections(order):
    """Q per second order section of a Butterworth of that order, None for a first order section."""
    odd = order & 1
    return [None] * odd + [1 / (2 * math.cos(math.pi * (k + 1) / order if odd else math.pi * (2 * k + 1) / (2 * order)))
                           for k in range(order // 2)]


def response(el, freqs, rate):
    """Complex response of an element at the frequencies, None if it leaves the levels alone."""
    cid, v = el["cid"], el["v"]
    try:
        if cid == GAIN:
            return [10 ** (v["gain"] / 20)] * len(freqs)
        if cid == MUTE:
            return [1e-9 if v["state"] == 1 else 1.0] * len(freqs)
        if cid == FIR:
            taps = el.get("taps") or []
            return [sum(c * cmath.exp(-2j * math.pi * f / rate * n) for n, c in enumerate(taps)) for f in freqs] if taps else None
        if cid not in (CLASSIC, PARAM):
            return None
        g = math.tan(math.pi * min(v["freq"], rate * 0.499) / rate)
        t = [1j * math.tan(math.pi * min(f, rate * 0.499) / rate) for f in freqs]
        if cid == PARAM:
            a, k = 10 ** (v["gain"] / 40), 1 / v["q"]
            if v["shape"] == 2:
                return [section(x / (g / math.sqrt(a)), k, 1, k * (a - 1), a * a - 1) for x in t]
            if v["shape"] == 3:
                return [section(x / (g * math.sqrt(a)), k, a * a, k * (1 - a) * a, 1 - a * a) for x in t]
            return [section(x / g, k / a, 1, (k / a) * (a * a - 1), 0) for x in t]
        high, order = v["passband"] == 1, v["order"]
        qs = pass_sections(order)
        if v["shape"] == 4:                         # Linkwitz-Riley: the Butterworth of half the order, twice
            qs = [0.5] if order == 2 else pass_sections(order // 2) * 2
        out = []
        for x in t:
            s, h = x / g, 1
            for q in qs:
                if q is None:
                    h *= s / (1 + s) if high else 1 / (1 + s)
                else:
                    h *= section(s, 1 / q, 1, -1 / q, -1) if high else section(s, 1 / q, 0, 0, 1)
            out.append(h)
        return out
    except (KeyError, ZeroDivisionError, ValueError, OverflowError):
        return None                                 # not all values read yet


def level(h):
    return 20 * math.log10(max(abs(h), 1e-9))


# ---------------------------------------------------------------------- the model
class Dsp:
    """The Processing block of one device. `members` is what Probe found in it: [(object number, class, role)]."""

    def __init__(self, link, members):
        self.link, self.oca = link, link.oca
        self.strips = [{"ono": ono, "role": role, "side": role.split()[0], "elems": [], "follows": None}
                       for ono, cid, role in members if cid == BLOCK]
        # Link groups, the first member the master. A node has one per side, for its two strips; a stage box one
        # per strip ("<role of the strip> Link"), of the strips that run the chain of that one.
        by_role = {s["role"]: s["ono"] for s in self.strips}
        links = [(role[:-4].strip(), ono) for ono, cid, role in members if cid == GROUP and role.endswith("Link")]
        self.groups = {name.replace("Output", "Out").replace("Input", "In"): ono          # side -> its link group
                       for name, ono in links if name not in by_role}
        self.masters = {by_role[name]: ono for name, ono in links if name in by_role}     # strip -> its link group
        self.ono = {role: ono for ono, _cid, role in members}
        self.linked = {}                # side -> [object number of the master strip, of the one that follows]
        self.status = {"budget": 0.0, "load": 0.0, "load_max": 100.0, "late": 0, "fir_free": 0,
                       "fir_pool": 0, "stored": True}
        self.pending = {}               # (object number, property) -> value to write soon
        self.preset = {}                # object number of an element made here -> the values it was given
        self.reading, self.read_t = 0, 0.0      # a reread is under way (2: and another one is due), since when
        self.timer = QTimer()
        self.timer.setSingleShot(True)
        self.timer.setInterval(50)
        self.timer.timeout.connect(self.flush)

    def strip(self, ono):
        return next((s for s in self.strips if s["ono"] == ono), None)

    def chain(self, strip):
        """The elements a strip runs: its own, or those of the strip it follows."""
        return (self.strip(strip["follows"]) or strip)["elems"] if strip["follows"] else strip["elems"]

    # ---- device -> here
    def ask(self, ono, level, index, fmt, ranged, cb):
        """cb(value, min, max); min and max None for a value without range."""
        def done(status, p):
            n = 8 if fmt == "d" else struct.calcsize(fmt)
            if status or len(p) < (16 if fmt == "d" else 3 * n if ranged else n) or not self.link.fresh(ono):
                return
            if fmt == "d":                          # value and reference, then min and max
                value, (lo, hi) = sum(struct.unpack(">ff", p[:8])), struct.unpack(">ff", p[8:16])
            else:
                value, lo, hi = (struct.unpack(f">3{fmt}", p[:3 * n]) if ranged else
                                 struct.unpack(f">{fmt}", p[:n]) + (None, None))
            cb(value, lo, hi)
        self.oca.call(ono, level, index, cb=done)

    def poll(self, everything=True):
        """The state of the block. everything=False: the values only of elements that are new."""
        st, o = self.status, self.ono
        self.ask(o.get("Budget", 0), 5, 1, "f", True, lambda v, _lo, _hi: st.update(budget=v))
        self.ask(o.get("Load", 0), 5, 1, "f", True, lambda v, _lo, hi: st.update(load=v, load_max=hi))
        self.ask(o.get("LateBlocks", 0), 5, 1, "i", True, lambda v, _lo, _hi: st.update(late=v))
        self.ask(o.get("FirFree", 0), 5, 1, "i", True, lambda v, _lo, hi: st.update(fir_free=v, fir_pool=hi))
        self.ask(o.get("Stored", 0), 5, 1, "B", False, lambda v, _lo, _hi: st.update(stored=bool(v)))
        for side, ono in self.groups.items():
            self.oca.call(ono, 3, 1, cb=lambda status, p, side=side: self.got_link(side, status, p))
        for master, ono in self.masters.items():
            self.oca.call(ono, 3, 1, cb=lambda status, p, master=master: self.got_followers(master, status, p))
        for s in self.strips:
            self.oca.call(s["ono"], 3, 5, cb=lambda status, p, s=s: self.got_members(s, status, p, everything))

    def got_link(self, side, status, p):
        if status or len(p) < 2 or not self.link.fresh(self.groups[side]):
            return
        n = struct.unpack(">H", p[:2])[0]
        pair = list(struct.unpack(f">{n}I", p[2:2 + 4 * n])) if len(p) >= 2 + 4 * n else []
        self.linked[side] = pair if len(pair) == 2 else []
        for s in self.strips:
            if s["side"] == side:
                s["follows"] = pair[0] if len(pair) == 2 and s["ono"] == pair[1] else None

    def got_followers(self, master, status, p):
        """The group of a strip: itself, then the strips that run its chain; empty without any."""
        if status or len(p) < 2 or not self.link.fresh(self.masters[master]):
            return
        n = struct.unpack(">H", p[:2])[0]
        mine = list(struct.unpack(f">{n}I", p[2:2 + 4 * n]))[1:] if len(p) >= 2 + 4 * n else []
        for s in self.strips:
            if s["ono"] in mine:
                s["follows"] = master
            elif s["follows"] == master:
                s["follows"] = None

    def got_members(self, strip, status, p, everything=True):
        """OcaBlock.GetActionObjects: the chain in its order. Elements that are known keep their values."""
        if status or len(p) < 2 or not self.link.fresh(strip["ono"]):
            return
        known, elems = {e["ono"]: e for e in strip["elems"]}, []
        try:
            n, p = struct.unpack(">H", p[:2])[0], p[2:]
            for _ in range(n):
                ono, fields = struct.unpack(">IH", p[:6])
                cid = struct.unpack(f">{fields}H", p[6:6 + 2 * fields])
                p = p[8 + 2 * fields:]
                e = known.get(ono)
                if not e or e["cid"] != cid:
                    e = {"ono": ono, "cid": cid, "on": True, "v": self.preset.pop(ono, {}), "span": {}, "taps": None, "most": 0}
                elems.append(e)
        except struct.error:
            return
        other = [e["ono"] for e in elems] != [e["ono"] for e in strip["elems"]]
        strip["elems"] = elems
        if other:                                   # show it now, the values follow
            self.link.changed.emit()
        for e in elems:
            if e["cid"] in PROPS and (everything or e["ono"] not in known):
                self.read(e)

    def read(self, e):
        ono = e["ono"]
        self.ask(ono, 2, 1, "B", False, lambda v, _lo, _hi: e.update(on=bool(v)))
        for name, (index, fmt, ranged, scale) in PROPS[e["cid"]].items():
            def got(v, lo, hi, name=name, scale=scale):
                if (ono, name) in self.pending:
                    return
                e["v"][name] = v * scale if scale != 1 else v
                if lo is not None:
                    e["span"][name] = (lo * scale, hi * scale)
            self.ask(ono, 4, index, fmt, ranged, got)
        if e["cid"] == FIR:                         # the length; the coefficients when it is another
            def length(n, _lo, hi):
                e["most"] = hi
                if e["taps"] is None or len(e["taps"]) != n:
                    self.oca.call(ono, 4, 2, cb=lambda status, p: self.got_taps(e, status, p))
            self.ask(ono, 4, 1, "I", True, length)

    @staticmethod
    def got_taps(e, status, p):
        if not status and len(p) >= 2:
            n = struct.unpack(">H", p[:2])[0]
            if len(p) >= 2 + 4 * n:
                e["taps"] = list(struct.unpack(f">{n}f", p[2:2 + 4 * n]))

    # ---- here -> device
    def done(self, ono, what, then=None):
        """Callback for a command: says what the device refused, reads the state again."""
        def cb(status, p):
            if status:
                why = {16: "no room for it: the budget, the 12 places of the strip or the FIR filters are used up",
                       9: "the strip follows another one, or others follow it"}.get(status, STATUS.get(status, f"status {status}"))
                self.link.say(f"{what}: {why}")
            elif then:
                then(p)
            self.link.hold.pop(ono, None)
            for e in [e for s in self.strips for e in s["elems"] if e["ono"] == ono]:
                self.read(e)                        # it is another kind now
            self.reread()
        return cb

    def reread(self):
        """The processing again, without waiting for the next round of the link. One reading at a time: a
        command that ends while one is under way starts another when that is through."""
        if self.reading and time.monotonic() - self.read_t < 5:
            self.reading = 2
            return
        self.reading, self.read_t = 1, time.monotonic()
        self.poll(False)
        self.oca.call(self.strips[0]["ono"] if self.strips else 0, 1, 5, cb=lambda _status, _p: self.reread_done())

    def reread_done(self):
        again, self.reading = self.reading == 2, 0
        self.link.changed.emit()
        if again:
            self.reread()

    def command(self, ono, level, index, params, what, then=None):
        self.status["stored"] = False
        self.link.hold[ono] = time.monotonic()
        self.oca.call(ono, level, index, params, 1, self.done(ono, what, then), first=True)

    def set(self, e, name, value, clamp=True):
        """A value of an element, clamped to its range; written a moment later (sliders, drags)."""
        lo, hi = e["span"].get(name, (None, None))
        if lo is not None and clamp:
            value = min(max(value, lo), hi)
        if e["v"].get(name) == value:
            return
        e["v"][name] = value
        self.status["stored"] = False
        self.pending[(e["ono"], name)] = (e, value)
        self.link.hold[e["ono"]] = time.monotonic()
        if not self.timer.isActive():
            self.timer.start()

    def flush(self):
        pending, self.pending = self.pending, {}
        for (ono, name), (e, value) in pending.items():
            index, fmt, _ranged, scale = PROPS[e["cid"]][name]
            data = struct.pack(">ff", value, 0.0) if fmt == "d" else struct.pack(">" + fmt, value / scale if fmt == "f" else int(value))
            if name in RETYPES:                     # the other values are others now: read them when it is done
                self.command(ono, 4, index + 1, data, f"{title(e)}")
            else:
                self.link.hold[ono] = time.monotonic()
                self.oca.call(ono, 4, index + 1, data, 1, cb=lambda status, _p, ono=ono: self.link.refused(ono, status), first=True)

    def enable(self, e, on):
        e["on"] = on
        self.status["stored"] = False
        self.link.write(e["ono"], "?", on, level=2, index=2)

    def add(self, strip, cid, first=None):
        """A new element at the end of the chain (OcaBlock.ConstructActionObject); `first`: properties to set."""
        def made(p):
            if len(p) >= 4 and first:
                ono = struct.unpack(">I", p[:4])[0]
                self.preset[ono] = dict(first)
                for name, value in first.items():
                    index, fmt, _ranged, _scale = PROPS[cid][name]
                    self.oca.call(ono, 4, index + 1, struct.pack(">" + fmt, value), 1, first=True)
        self.command(strip["ono"], 3, 2, struct.pack(f">H{len(cid)}H", len(cid), *cid), "new element", made)

    def remove(self, strip, e):
        strip["elems"] = [x for x in strip["elems"] if x is not e]
        self.command(strip["ono"], 3, 4, struct.pack(">I", e["ono"]), "remove")

    def move(self, strip, e, to):
        """An element to another place of its chain. OcaBlock.AddSignalPath says what it comes directly after:
        an element (from its output), or the block itself (from its input) for the first place."""
        rest = [x for x in strip["elems"] if x is not e]
        to = min(max(to, 0), len(rest))
        if rest[:to] + [e] + rest[to:] == strip["elems"]:
            return
        strip["elems"] = rest[:to] + [e] + rest[to:]

        def port(ono, output):
            name = b"Out" if output else b"In"
            return struct.pack(">IBHH", ono, 2 if output else 1, 1, len(name)) + name
        src = port(rest[to - 1]["ono"], True) if to else port(strip["ono"], False)
        self.command(strip["ono"], 3, 7, src + port(e["ono"], False), "move")

    def link_side(self, side, master=None):
        """Both strips of a side run the chain of `master` (OcaGroup.SetMembers, the master first); None unlinks."""
        mine = [s["ono"] for s in self.strips if s["side"] == side]
        pair = [master] + [o for o in mine if o != master] if master else []
        if len(pair) not in (0, 2) or side not in self.groups:
            return
        self.linked[side] = pair
        self.command(self.groups[side], 3, 2, struct.pack(f">H{len(pair)}I", len(pair), *pair), "link")

    def follow(self, strip, master=None):
        """A strip of a stage box runs the chain of `master` (OcaGroup.AddMember of the master's group) or, None,
        its own again, a copy of that chain (RemoveMember)."""
        old = strip["follows"]
        if master == old or (master or old) not in self.masters:
            return
        strip["follows"] = master
        if master:
            strip["elems"] = []
        self.command(self.masters[master or old], 3, 3 if master else 4, struct.pack(">I", strip["ono"]),
                     "link" if master else "unlink")

    def load_fir(self, e, taps):
        e["taps"] = list(taps)
        self.command(e["ono"], 4, 3, struct.pack(f">H{len(taps)}f", len(taps), *taps), "FIR coefficients")

    def store(self):
        self.status["stored"] = True
        self.link.write(self.ono["Stored"], "?", True)
