"""OCP.1 (AES70 over TCP): one session with a device, and the classes and status codes this program knows."""
import struct
import time

from PyQt6.QtCore import QObject, QTimer, pyqtSignal
from PyQt6.QtNetwork import QAbstractSocket, QTcpSocket

OCA_PORT = 65000

# AES70 classes
BLOCK, MEDIA_CLOCK, MATRIX = (1, 1, 3), (1, 2, 15), (1, 1, 5)
TEMPERATURE = (1, 1, 2, 5)          # OcaTemperatureSensor: degrees Celsius, property 4.1 with its range
SWITCH = (1, 1, 1, 4)               # OcaSwitch: one of a few positions, which the device names (GetPositionNames)
# the basic actuators and sensors (value is property 5.1): class -> (value type, writable, Get returns value, min, max)
BASIC = {(1, 1, 1, 1, 1): ("?", True, False), (1, 1, 1, 1, 4): ("i", True, True), (1, 1, 1, 1, 6): ("B", True, True),
         (1, 1, 1, 1, 7): ("H", True, True), (1, 1, 1, 1, 12): ("s", True, False),
         (1, 1, 2, 1, 1): ("?", False, False), (1, 1, 2, 1, 4): ("i", False, True), (1, 1, 2, 1, 12): ("s", False, False),
         SWITCH: ("H", True, True)}           # its position, property 4.1


def level(cid):
    """Level of the value's Get (index 1) and Set (2) methods of a class of BASIC."""
    return 4 if cid == SWITCH else 5


def pick(names, text):
    """Position of a switch from what was typed: its number, its name, or the first name that starts with
    the text or else has it in it (case ignored); None if there is none."""
    if text.isdigit():
        return int(text) if int(text) < len(names) else None
    low = [n.lower() for n in names]
    t = text.lower()
    for test in (lambda n: n == t, lambda n: n.startswith(t), lambda n: t in n):
        found = [i for i, n in enumerate(low) if test(n)]
        if found:
            return found[0]
    return None
STATUS = {2: "device error", 3: "locked", 4: "bad format", 5: "no such object", 6: "parameter error",
          7: "value out of range", 8: "not implemented", 9: "not possible now", 10: "processing failed",
          11: "no such method", 14: "answer too long", 15: "permission denied", 16: "out of memory", 17: "busy"}


class Oca(QObject):
    """One OCP.1 session. Commands go out one at a time, the next one when
    the answer to the previous has arrived (firmware before the send queue
    check in aes70_net.c drops the session on a burst of commands). Answers
    come through callbacks cb(status, params), params = raw parameter bytes.
    Writes go out before the reads that wait (a poll round is a long queue)."""
    state = pyqtSignal(str)             # "connecting", "connected", "offline"

    def __init__(self):
        super().__init__()
        self.sock = QTcpSocket(self)
        self.sock.setSocketOption(QAbstractSocket.SocketOption.LowDelayOption, 1)   # small commands, one at a time
        self.sock.connected.connect(self._connected)
        self.sock.disconnected.connect(self._closed)
        self.sock.errorOccurred.connect(lambda _e: self._closed())
        self.sock.readyRead.connect(self._read)
        self.host, self.port = "", OCA_PORT
        self.buf = b""
        self.pending = {}               # handle -> (callback, time sent): the command in flight
        self.queue = []                 # (ono, level, index, params, nparams, callback)
        self.first = 0                  # so many at the head of the queue are writes
        self.handle = 1
        self.online = False
        self.tick = QTimer(self)
        self.tick.timeout.connect(self._tick)
        self.tick.start(1000)

    def open(self, host, port=OCA_PORT):
        self.host, self.port = host, port
        self.sock.abort()
        self._reset()
        if host:
            self.state.emit("connecting")
            self.sock.connectToHost(host, port)

    def ip(self):
        """Address of the device (the host may have been given by name)."""
        return self.sock.peerAddress().toString().replace("::ffff:", "") if self.online else ""

    def _reset(self):
        self.buf, self.pending, self.queue, self.first, self.online = b"", {}, [], 0, False

    def _connected(self):
        self.online = True
        self._pdu(4, struct.pack(">H", 2))          # keepalive, heartbeat 2 s
        self.state.emit("connected")

    def _closed(self):
        was = self.online or self.sock.state() != QAbstractSocket.SocketState.UnconnectedState
        self._reset()
        if was:
            self.sock.abort()
        self.state.emit("offline")

    def _tick(self):
        if not self.host:
            return
        if self.sock.state() == QAbstractSocket.SocketState.UnconnectedState:
            self.state.emit("connecting")
            self.sock.connectToHost(self.host, self.port)
        elif self.online:
            if any(time.monotonic() - t > 4 for _cb, t in self.pending.values()):
                self._closed()                      # no answer: start over
            else:
                self._pdu(4, struct.pack(">H", 2))

    def _pdu(self, kind, body):
        self.sock.write(b"\x3b" + struct.pack(">HIBH", 1, 9 + len(body), kind, 1) + body)

    def call(self, ono, level, index, params=b"", nparams=0, cb=None, first=False):
        if not self.online:
            return
        self.queue.insert(self.first if first else len(self.queue), (ono, level, index, params, nparams, cb))
        self.first += first
        self._next()

    def _next(self):
        if self.pending or not self.queue:
            return
        ono, level, index, params, nparams, cb = self.queue.pop(0)
        self.first = max(self.first - 1, 0)
        h = self.handle
        self.handle = self.handle % 0x7FFFFFFF + 1
        self.pending[h] = (cb, time.monotonic())
        self._pdu(1, struct.pack(">IIIHHB", 17 + len(params), h, ono, level, index, nparams) + params)

    def _read(self):
        self.buf += bytes(self.sock.readAll())
        while len(self.buf) >= 10:
            if self.buf[0] != 0x3B:
                self._closed()
                return
            _ver, size, kind, count = struct.unpack(">HIBH", self.buf[1:10])
            if len(self.buf) < size + 1:
                return
            body, self.buf = self.buf[10:size + 1], self.buf[size + 1:]
            if kind != 3:                           # keepalive, notification
                continue
            for _ in range(count):
                if len(body) < 10:
                    break
                rsize, h, status, _n = struct.unpack(">IIBB", body[:10])
                params, body = body[10:rsize], body[rsize:]
                cb, _t = self.pending.pop(h, (None, 0))
                if cb:
                    cb(status, params)
            self._next()

    # Values. A type is a struct format character ("?" OcaBoolean, "B" uint8, "H" uint16, "i" int32, "f" float32)
    # or "s" for OcaString. The basic actuators and sensors have their value as property 5.1 (Get = 5.1,
    # Set = 5.2); OcaGain and OcaMute are one level up (4.1 / 4.2).
    @staticmethod
    def decode(p, fmt, count=1):
        """`count` values of one type from the parameters of a response, None if they are not there."""
        if fmt == "s":
            n = struct.unpack(">H", p[:2])[0] if len(p) >= 2 else -1
            return [p[2:2 + n].decode(errors="replace")] if 0 <= n <= len(p) - 2 else None
        size = struct.calcsize(fmt) * count
        return list(struct.unpack(f">{count}{fmt}", p[:size])) if len(p) >= size else None

    @staticmethod
    def decode_list(p, fmt):
        """An OcaList of strings ("s") or booleans ("?") from the parameters of a response, [] if it is not one."""
        try:
            n, p = struct.unpack(">H", p[:2])[0], p[2:]
            found = []
            for _ in range(n):
                if fmt == "s":
                    size = struct.unpack(">H", p[:2])[0]
                    found.append(p[2:2 + size].decode(errors="replace"))
                    p = p[2 + size:]
                else:
                    found.append(bool(p[0]))
                    p = p[1:]
            return found
        except (struct.error, IndexError):
            return []

    @staticmethod
    def encode(fmt, value):
        if fmt == "s":
            b = value.encode()
            return struct.pack(">H", len(b)) + b
        return struct.pack(">" + fmt, float(value) if fmt == "f" else bool(value) if fmt == "?" else int(value))

    def get(self, ono, fmt, cb, level=5, index=1):
        """cb(value); nothing happens when the device does not answer with one."""
        def done(status, p):
            v = self.decode(p, fmt) if status == 0 else None
            if v:
                cb(v[0])
        self.call(ono, level, index, cb=done)

    def get_range(self, ono, fmt, cb, level=5):
        """For the classes whose Get returns value, min, max: cb(value, min, max)."""
        def done(status, p):
            v = self.decode(p, fmt, 3) if status == 0 else None
            if v:
                cb(*v)
        self.call(ono, level, 1, cb=done)

    def set(self, ono, fmt, value, cb=None, level=5, index=2):
        """cb(status)"""
        self.call(ono, level, index, self.encode(fmt, value), 1, cb=lambda s, _p: cb(s) if cb else None, first=True)
