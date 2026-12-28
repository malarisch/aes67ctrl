"""What comes over the network besides OCP.1: the devices (mDNS), the announced streams (SAP) and the levels
of RTP streams for the meters."""
import math
import re
import socket
import struct
import sys

from PyQt6.QtCore import QObject, QSettings, QSocketNotifier, QTimer, pyqtSignal
from PyQt6.QtNetwork import QHostAddress, QUdpSocket

from .oca import OCA_PORT

try:
    import numpy as np
except ImportError:                     # no meters without numpy
    np = None

RTP_PORT = 5004
SAP_GROUP, SAP_PORT = "239.255.255.255", 9875


def local_ip(peer):
    """Address of the interface that reaches `peer` (also used for multicast)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((peer, 9))
        return s.getsockname()[0]
    except OSError:
        return "0.0.0.0"
    finally:
        s.close()


def mcast_socket(port):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if sys.platform == "darwin":            # BSD: sharing the port with other programs takes this as well
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 2 << 20)
    s.setsockopt(socket.IPPROTO_IP, socket.IP_PKTINFO, 1)
    s.bind(("", port))
    s.setblocking(False)
    return s


def membership(s, group, ifip, join):
    try:
        s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP if join else socket.IP_DROP_MEMBERSHIP,
                     socket.inet_aton(group) + socket.inet_aton(ifip))
    except OSError:
        pass


# ------------------------------------------------------------ device discovery
def mdns_query():
    """PTR question for _oca._tcp.local with the unicast-response bit set."""
    q = b"".join(bytes([len(x)]) + x for x in (b"_oca", b"_tcp", b"local")) + b"\0"
    return struct.pack(">HHHHHH", 0, 0, 1, 0, 0, 0) + q + struct.pack(">HH", 12, 0x8001)


def mdns_service(pkt):
    """(instance, port) of the _oca._tcp service in an mDNS answer: the first label of its PTR record and the
    port of its SRV record (OCA_PORT without one). None if the packet has no such PTR."""
    def name(off):
        labels, jumps = [], 0
        while off < len(pkt) and jumps < 8:
            n = pkt[off]
            if n == 0:
                return labels, off + 1
            if n & 0xC0:
                sub, _ = name(((n & 0x3F) << 8) | pkt[off + 1])
                return labels + sub, off + 2
            labels.append(pkt[off + 1:off + 1 + n].decode(errors="replace"))
            off += 1 + n
        return labels, off
    inst, port = None, OCA_PORT
    try:
        qd, an, ns, ar = struct.unpack(">HHHH", pkt[4:12])
        off = 12
        for _ in range(qd):
            off = name(off)[1] + 4
        for _ in range(an + ns + ar):
            owner, off = name(off)
            rtype, _cls, _ttl, rlen = struct.unpack(">HHIH", pkt[off:off + 10])
            off += 10
            if rtype == 12 and inst is None:
                labels, _ = name(off)
                if "_oca" in labels:
                    inst = labels[0]
            elif rtype == 33 and "_oca" in owner:               # SRV: priority, weight, port, target
                port = struct.unpack(">H", pkt[off + 4:off + 6])[0]
            off += rlen
    except (struct.error, IndexError):
        pass
    return (inst, port) if inst is not None else None


class Browser(QObject):
    """Asks for _oca._tcp every three seconds: found(instance, address, port) for every answer."""
    found = pyqtSignal(str, str, int)

    def __init__(self):
        super().__init__()
        self.sock = QUdpSocket(self)
        self.sock.bind(QHostAddress(QHostAddress.SpecialAddress.AnyIPv4), 0)
        self.sock.readyRead.connect(self._read)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.ask)
        self.timer.start(3000)
        self.ask()

    def ask(self):
        self.sock.writeDatagram(mdns_query(), QHostAddress("224.0.0.251"), 5353)

    def _read(self):
        while self.sock.hasPendingDatagrams():
            d = self.sock.receiveDatagram()
            service = mdns_service(bytes(d.data()))
            if service:
                self.found.emit(service[0], d.senderAddress().toString().replace("::ffff:", ""), service[1])


# --------------------------------------------------------- SAP stream discovery
class Sap(QObject):
    """The streams on the network: {(group, port): info}. Those announced with SAP, and those added by hand
    in this program because nothing announces them: they are kept in its settings and are sources for every
    device like the announced ones. Whether a device can receive one is Device.refuses()."""
    changed = pyqtSignal()
    STORE = "streams/manual"

    def __init__(self):
        super().__init__()
        self.heard = {}                 # announced
        self.manual = {}                # added by hand
        for text in QSettings("OpenMixerProject", "aes67ctrl").value(self.STORE) or []:
            m = re.fullmatch(r"(\d+\.\d+\.\d+\.\d+):(\d+)\|(\d+)\|(\d+)\|(.*)", str(text))
            if m:                       # anything else is not an address: forgotten with the next change
                self.manual[(m[1], int(m[2]))] = self.by_hand(m[1], int(m[2]), int(m[3]), int(m[4]), m[5])
        try:
            self.sock = mcast_socket(SAP_PORT)
        except OSError:
            self.sock = None
            return
        membership(self.sock, SAP_GROUP, local_ip(SAP_GROUP), True)
        self.notifier = QSocketNotifier(self.sock.fileno(), QSocketNotifier.Type.Read, self)
        self.notifier.activated.connect(self._read)

    @property
    def streams(self):
        return {**self.manual, **self.heard}        # an announcement knows better

    @staticmethod
    def by_hand(group, port, n, spp, name, rate=48000):
        return {"name": name or f"{group}:{port}", "origin": None, "group": group, "port": port, "n": n,
                "format": f"L24/{rate}/{n}", "enc": "L24", "rate": rate, "ptime": 1000 * spp / rate, "spp": spp}

    def add(self, addr, n, spp=48, name=""):
        """A stream nothing announces: L24 at 48 kHz, as the devices take it."""
        self.manual[addr] = self.by_hand(addr[0], addr[1], n, spp, name.replace("|", " ").strip())
        self.save()

    def remove(self, addr):
        if self.manual.pop(addr, None):
            self.save()

    def save(self):
        QSettings("OpenMixerProject", "aes67ctrl").setValue(
            self.STORE, [f"{g}:{p}|{i['n']}|{i['spp']}|{'' if i['name'] == f'{g}:{p}' else i['name']}"
                         for (g, p), i in self.manual.items()])
        self.changed.emit()

    def _read(self):
        dirty = False
        for _ in range(50):
            try:
                d, addr = self.sock.recvfrom(4096)
            except OSError:
                break
            i = d.find(b"v=0")
            if i < 0 or len(d) < 8:
                continue
            info = self.parse(d[i:].decode(errors="replace"), addr[0])
            if not info:
                continue
            key = (info["group"], info["port"])
            if d[0] & 0x04:                         # deletion
                dirty |= self.heard.pop(key, None) is not None
            elif self.heard.get(key) != info:
                self.heard[key] = info
                dirty = True
        if dirty:
            self.changed.emit()

    @staticmethod
    def parse(sdp, sender):
        def field(pattern):
            m = re.search(pattern, sdp, re.M)
            return m[1].strip() if m else None
        group, port = field(r"^c=IN IP4 ([\d.]+)"), field(r"^m=audio (\d+)")
        if not group or not port:
            return None
        fmt = re.search(r"^a=rtpmap:\d+ (\w+)/(\d+)(?:/(\d+))?", sdp, re.M)
        enc, rate, n = (fmt[1], int(fmt[2]), int(fmt[3] or 1)) if fmt else ("?", 0, 0)
        ptime = float(field(r"^a=ptime:([\d.]+)") or 1.0)       # ms; AES67 default
        return {"name": field(r"^s=(.*)$") or group, "origin": field(r"^o=\S+ \S+ \S+ IN IP4 (\S+)") or sender,
                "group": group, "port": int(port), "n": n, "format": f"{enc}/{rate}/{n}",
                "enc": enc, "rate": rate, "ptime": ptime, "spp": round(ptime * rate / 1000)}


# ------------------------------------------------------------------- meters
class Levels(QObject):
    """Peak levels of RTP L24 streams: joins the groups, looks at every 4th
    packet. take() returns {(group, port): [peak per channel, 0..2^23]}."""

    def __init__(self):
        super().__init__()
        self.socks = {}                 # port -> (socket, notifier)
        self.joined = {}                # (group, port) -> channels
        self.ifip = "0.0.0.0"
        self.peaks, self.count = {}, {}

    def configure(self, ifip, streams):
        """streams: {(group, port): channels} to listen to."""
        if np is None:
            return
        if ifip != self.ifip:
            self.close()
            self.ifip = ifip
        for key in set(self.joined) - set(streams):
            membership(self.socks[key[1]][0], key[0], self.ifip, False)
            self.peaks.pop(key, None)
        for key in set(streams) - set(self.joined):
            if key[1] not in self.socks:
                try:
                    s = mcast_socket(key[1])
                except OSError:
                    continue
                n = QSocketNotifier(s.fileno(), QSocketNotifier.Type.Read, self)
                n.activated.connect(lambda _fd, port=key[1]: self._read(port))
                self.socks[key[1]] = (s, n)
            membership(self.socks[key[1]][0], key[0], self.ifip, True)
        self.joined = dict(streams)

    def close(self):
        for s, n in self.socks.values():
            n.setEnabled(False)
            s.close()
        self.socks, self.joined, self.peaks = {}, {}, {}

    def _read(self, port):
        s = self.socks[port][0]
        for _ in range(600):
            try:
                d, anc, _flags, _addr = s.recvmsg(2048, 128)
            except OSError:
                return
            group = next((socket.inet_ntoa(c[2][8:12]) for c in anc if c[1] == socket.IP_PKTINFO), None)
            key = (group, port)
            n = self.joined.get(key)
            if not n:
                continue
            self.count[key] = self.count.get(key, 0) + 1
            if self.count[key] & 3:
                continue
            pl = d[12 + 4 * (d[0] & 15):]
            frames = len(pl) // (3 * n)
            if not frames:
                continue
            a = np.frombuffer(pl, dtype=np.uint8, count=frames * n * 3).reshape(frames, n, 3).astype(np.int32)
            v = ((a[:, :, 0] ^ 0x80) - 0x80) << 16 | a[:, :, 1] << 8 | a[:, :, 2]
            peak = np.abs(v).max(axis=0)
            old = self.peaks.get(key)
            self.peaks[key] = peak if old is None or len(old) != n else np.maximum(old, peak)

    def take(self):
        out, self.peaks = self.peaks, {}
        return out


def to_db(peak):
    return 20 * math.log10(peak / 8388608) if peak >= 1 else -120.0
