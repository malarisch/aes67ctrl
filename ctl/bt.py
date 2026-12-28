"""Bluetooth audio of a node (ESP32-S31) from the command line: aes67ctrl.py bt host[:port] command ...

The blocks "Bluetooth", "Auracast", "BluetoothReceiver" and "BluetoothTransmitter" of the device, found as the
window finds everything: the blocks of the root block by their role, their members by their role and class (the
basic actuators and sensors of oca.py). No window and no mDNS here: one session, one command at a time."""
import argparse
import re
import socket
import struct
import sys
import time

from .devices import ONO_ROOT
from .oca import BASIC, BLOCK, OCA_PORT, STATUS, SWITCH, Oca, level, pick

SCAN_S = 15                         # the inquiry of the device takes 10 s

USAGE = """commands:
  status                            everything below, as the device has it now
  name [<name>]                     Bluetooth name of the device ("" = its host name)
  auracast [<setting> ...]          on | off | name <n> | code <c>|none | preset <p> | channels <c> | context <c>
                                    | hqpreset <p>|none | hqchannels <c> | hqcontext <c>   (second subgroup, 48 kHz)
                                    | id <random|0x123456> | pd <us> | immediate on|off | txpower <dBm> | fifo <n>
                                    preset, channels and context are what the device names them (shown by
                                    "auracast choices"): the number, the name or its start, e.g. 48_2_1, stereo
  receiver [<setting> ...]          on | off | discoverable on|off | disconnect      (a phone plays to the node)
  transmitter [<setting> ...]       on | off | connect <address>|none | disconnect   (the node plays to a speaker)
                                    | volume <0..127>   (of the speaker: headphones like AirPods take it from here)
  scan [results]                    look for Bluetooth devices (takes 10 s) and list them; results: the last list
  unpair <address>|all              forget a paired device

Several settings can follow auracast, receiver and transmitter; they are written in the order given, e.g.
  aes67ctrl.py bt 192.168.1.50 auracast name "Stage left" preset 48_2_1 channels stereo code none on
Without a setting these three show their part of the status.
The channels of the Bluetooth audio are inputs and outputs "BT 1" / "BT 2" of the routing matrix while a
Bluetooth feature is on."""


class Session:
    """One OCP.1 session that waits for every answer (the PDUs are those of oca.py)."""

    def __init__(self, host, port):
        self.sock = socket.create_connection((host, port), timeout=4)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.buf = b""
        self.handle = 1
        self.alive = 0.0                # time of the last keepalive
        self.blocks = None              # role -> object number of the blocks in the root block
        self.roles = {}                 # role of a block -> {role: (object number, class)} of its members
        self.named = {}                 # object number of an OcaSwitch -> the names of its positions

    def pdu(self, kind, body):
        self.sock.sendall(b"\x3b" + struct.pack(">HIBH", 1, 9 + len(body), kind, 1) + body)

    def call(self, ono, level, index, params=b"", nparams=0):
        """-> (status, raw parameter bytes)"""
        if time.monotonic() - self.alive > 1:
            self.alive = time.monotonic()
            self.pdu(4, struct.pack(">H", 2))           # keepalive, heartbeat 2 s
        h = self.handle
        self.handle = self.handle % 0x7FFFFFFF + 1
        self.pdu(1, struct.pack(">IIIHHB", 17 + len(params), h, ono, level, index, nparams) + params)
        while True:
            while len(self.buf) < 10 or len(self.buf) < struct.unpack(">I", self.buf[3:7])[0] + 1:
                data = self.sock.recv(4096)
                if not data:
                    raise OSError("the device closed the connection")
                self.buf += data
            if self.buf[0] != 0x3B:
                raise OSError("not an OCP.1 answer")
            _ver, size, kind, count = struct.unpack(">HIBH", self.buf[1:10])
            body, self.buf = self.buf[10:size + 1], self.buf[size + 1:]
            if kind != 3:                               # keepalive, notification
                continue
            for _ in range(count):
                if len(body) < 10:
                    break
                rsize, rh, status, _n = struct.unpack(">IIBB", body[:10])
                params, body = body[10:rsize], body[rsize:]
                if rh == h:
                    return status, params

    def members(self, block):
        """OcaBlock.GetActionObjects: [(object number, class), ..], empty if the block is not there."""
        status, p = self.call(block, 3, 5)
        found = []
        try:
            n = struct.unpack(">H", p[:2])[0] if status == 0 else 0
            p = p[2:]
            for _ in range(n):
                ono, fields = struct.unpack(">IH", p[:6])
                found.append((ono, struct.unpack(f">{fields}H", p[6:6 + 2 * fields])))
                p = p[8 + 2 * fields:]                  # the class version follows
        except struct.error:
            pass
        return found

    def role(self, ono):                                # OcaRoot.GetRole
        status, p = self.call(ono, 1, 5)
        v = Oca.decode(p, "s") if status == 0 else None
        return v[0] if v else ""

    def find(self, block, role):
        """(object number, class) of a member of a block of the root block, None if the device has none."""
        if self.blocks is None:
            self.blocks = {self.role(ono): ono for ono, cid in self.members(ONO_ROOT) if cid == BLOCK}
        if block not in self.roles:
            self.roles[block] = {self.role(ono): (ono, cid) for ono, cid in self.members(self.blocks[block])
                                 if cid in BASIC} if block in self.blocks else {}
        return self.roles[block].get(role)

    def has(self, block):
        self.find(block, "")
        return block in self.blocks

    def names(self, block, role):
        """The names of the positions if the value is an OcaSwitch (the device says them), else []."""
        obj = self.find(block, role)
        if not obj or obj[1] != SWITCH:
            return []
        if obj[0] not in self.named:
            status, p = self.call(obj[0], 4, 5)         # GetPositionNames
            self.named[obj[0]] = Oca.decode_list(p, "s") if status == 0 else []
        return self.named[obj[0]]

    def get(self, block, role):
        """The value, None if the device does not have it or does not tell. Of a switch: "position (name)"."""
        obj = self.find(block, role)
        if not obj:
            return None
        status, p = self.call(obj[0], level(obj[1]), 1)
        v = Oca.decode(p, BASIC[obj[1]][0]) if status == 0 else None
        names = self.names(block, role)
        if v and names:
            return f"{v[0]} ({names[v[0]]})" if v[0] < len(names) else str(v[0])
        return v[0] if v else None

    def set(self, block, role, value):
        obj = self.find(block, role)
        if not obj or not BASIC[obj[1]][1]:
            sys.exit(f"the device has no setting {block} / {role}" if self.has(block) else
                     f"the device has no block {block} (firmware without it?)")
        ono, fmt = obj[0], BASIC[obj[1]][0]
        if isinstance(value, Choice):                   # by name: the device has the names
            names = self.names(block, role)
            at = pick(names, value) if names else int(value) if value.isdigit() else None
            if at is None:
                sys.exit(f"{block} / {role}: {value!r} is none of " + ", ".join(
                    f"{i} {n!r}" for i, n in enumerate(names)) if names else
                    f"{block} / {role}: this device does not name its values, give the number")
            value = at
        status, _p = self.call(ono, level(obj[1]), 2, Oca.encode(fmt, value), 1)
        if status:
            sys.exit(f"the device refused the change: {STATUS.get(status, f'status {status}')} "
                     f"({block} / {role} = {value!r}, object {ono})")
        print(f"{block} / {role} = {shown(value)}")


# ------------------------------------------------------- what is typed
def onoff(text):
    if text not in ("on", "off"):
        raise ValueError("on or off")
    return text == "on"


def address(text):
    if not re.fullmatch(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", text):
        raise ValueError("an address like AA:BB:CC:DD:EE:FF")
    return text.upper()


class Choice(str):
    """What was typed for a value the device names (an OcaSwitch): looked up when it is written (Session.set)."""


def text_of(least, most, what):
    def conv(text):
        if not least <= len(text.encode()) <= most:
            raise ValueError(f"{what} of {least} to {most} bytes")
        return text
    return conv


def broadcast_id(text):
    if text == "random":
        return text
    try:
        if not text.lower().startswith("0x") or not 0 <= int(text, 16) <= 0xFFFFFF:
            raise ValueError
    except ValueError:
        raise ValueError("random or 24 bits as 0x123456") from None
    return f"0x{int(text, 16):06X}"


# setting -> (role, what follows it; None: nothing, the value is "true")
ENABLED = {"on": ("Enabled", None, True), "off": ("Enabled", None, False)}
SETTINGS = {
    "Auracast": {"name": ("Name", text_of(4, 32, "a name")),
                 "code": ("Code", lambda t: "" if t == "none" else text_of(0, 16, "a code")(t)),
                 "preset": ("Preset", Choice),
                 "channels": ("Channels", Choice),
                 "id": ("BroadcastID", broadcast_id),
                 "pd": ("PresentationDelayUs", int),
                 "context": ("Context", Choice),
                 "hqpreset": ("HQPreset", Choice),           # the second, 48 kHz subgroup; none: without
                 "hqchannels": ("HQChannels", Choice),
                 "hqcontext": ("HQContext", Choice),
                 "immediate": ("ImmediateRendering", onoff),
                 "txpower": ("TxPowerDbm", int),
                 "fifo": ("FifoTarget", int)},
    "BluetoothReceiver": {"discoverable": ("Discoverable", onoff),
                          "disconnect": ("Disconnect", None, True)},
    "BluetoothTransmitter": {"connect": ("Peer", lambda t: "" if t == "none" else address(t)),
                             "volume": ("Volume", int),      # of the speaker, 0..127
                             "disconnect": ("Disconnect", None, True)},
}


def settings(block, words):
    """The words after auracast / receiver / transmitter as [(role, value), ..]; all of them are checked
    before the first is written."""
    known = dict(ENABLED, **SETTINGS[block])
    todo = []
    words = list(words)
    while words:
        word = words.pop(0)
        if word not in known:
            sys.exit(f"{word}: not a setting here ({', '.join(known)})")
        role, conv, *fixed = known[word]
        if conv is None:
            todo.append((role, fixed[0]))
            continue
        if not words:
            sys.exit(f"{word}: a value is missing")
        try:
            todo.append((role, conv(words.pop(0))))
        except ValueError as e:
            sys.exit(f"{word}: {e}" if str(e) and "invalid literal" not in str(e) else f"{word}: a number")
    return todo


# ------------------------------------------------------- what is shown
def shown(v):
    return "-" if v is None else ("yes" if v else "no") if isinstance(v, bool) else '""' if v == "" else str(v)


def ppm(v):
    return "-" if v is None else f"{v / 100:+.2f} ppm"


def table(title, s, block, rows):
    """rows: (label, role or text, how it is shown)"""
    print(title)
    if not s.has(block):
        print("  not in this device")
        return
    for name, role, *how in rows:
        v = s.get(block, role)
        print(f"  {name:<15}{how[0](v) if how else shown(v)}")


def show_bluetooth(s):
    table("Bluetooth", s, "Bluetooth", [("radio", "RadioOn", lambda v: "-" if v is None else "on" if v else "off"),
                                        ("address", "Address"), ("name", "Name"), ("scanning", "Scan")])


def show_auracast(s):
    table("Auracast", s, "Auracast", [
        ("enabled", "Enabled"), ("state", "State"), ("error", "Error"), ("streaming", "Streaming"), ("name", "Name"),
        ("preset", "Preset"), ("channels", "Channels"), ("context", "Context"),
        ("hq preset", "HQPreset"), ("hq channels", "HQChannels"), ("hq context", "HQContext"),
        ("encrypted", "Code", lambda v: "-" if v is None else "yes" if v else "no"),
        ("broadcast id", "BroadcastID"), ("active id", "ActiveBroadcastID"),
        ("pres. delay", "PresentationDelayUs", lambda v: "-" if v is None else f"{v} us"),
        ("tx power", "TxPowerDbm", lambda v: "-" if v is None else f"{v} dBm"),
        ("fifo fill", "FifoFill"), ("fifo target", "FifoTarget"), ("drift", "DriftCppm", ppm)])


def show_receiver(s):
    table("Receiver (A2DP sink, inputs BT 1 / BT 2)", s, "BluetoothReceiver", [
        ("enabled", "Enabled"), ("discoverable", "Discoverable"), ("state", "State"), ("peer", "Peer"),
        ("sample rate", "SampleRate", lambda v: "-" if v is None else f"{v} Hz"),
        ("fill", "Fill", lambda v: "-" if v is None else f"{v} frames"), ("drift", "DriftCppm", ppm),
        ("underruns", "Underruns")])


def show_transmitter(s):
    table("Transmitter (A2DP source, outputs BT 1 / BT 2)", s, "BluetoothTransmitter", [
        ("enabled", "Enabled"), ("peer", "Peer"), ("volume", "Volume"), ("state", "State"), ("packets", "Packets"), ("errors", "Errors")])


def results(s):
    """ScanResults, "AA:BB:CC:DD:EE:FF name;AA:.. name": one device per line."""
    text = s.get("Bluetooth", "ScanResults")
    if text is None:
        sys.exit("the device has no Bluetooth / ScanResults")
    found = [x.strip() for x in text.split(";") if x.split() and x.split()[0].strip("0:")]   # all zeros: no device
    print("\n".join(found) if found else "nothing found")


def scan(s):
    s.set("Bluetooth", "Scan", True)
    start, seen = time.monotonic(), False
    while time.monotonic() - start < SCAN_S:            # reads true while the device scans
        time.sleep(0.5)
        on = s.get("Bluetooth", "Scan")
        seen = seen or bool(on)
        if not on and (seen or time.monotonic() - start > 2):
            break
    else:
        print(f"still scanning after {SCAN_S} s; what was found so far:")
    results(s)


def main(argv):
    parser = argparse.ArgumentParser(prog="aes67ctrl.py bt", formatter_class=argparse.RawDescriptionHelpFormatter,
                                     usage="aes67ctrl.py bt host[:port] command ...", epilog=USAGE,
                                     description="Bluetooth audio of an AES67 node with the ESP32-S31 firmware: "
                                                 "Auracast transmitter, A2DP receiver and transmitter.")
    parser.add_argument("device", metavar="host[:port]", help=f"the node (AES70 / OCP.1, port {OCA_PORT} if not given)")
    sub = parser.add_subparsers(dest="cmd", metavar="command", required=True)
    sub.add_parser("status", help="radio, Auracast, receiver and transmitter")
    p = sub.add_parser("name", help="Bluetooth name of the device")
    p.add_argument("name", nargs="?", help='the new name, "" for the host name; without: show it')
    for cmd, block in (("auracast", "Auracast"), ("receiver", "BluetoothReceiver"),
                       ("transmitter", "BluetoothTransmitter")):
        words = ["on", "off"] + [w if SETTINGS[block][w][1] is None else f"{w} <value>" for w in SETTINGS[block]]
        p = sub.add_parser(cmd, help=" | ".join(words), epilog=USAGE, formatter_class=argparse.RawDescriptionHelpFormatter)
        p.add_argument("settings", nargs="*", metavar="setting", help=" | ".join(words) + "; without: show the state")
    p = sub.add_parser("scan", help="look for Bluetooth devices (10 s) and list them")
    p.add_argument("results", nargs="?", choices=["results"], help="only list what the last scan found")
    p = sub.add_parser("unpair", help="forget a paired device")
    p.add_argument("address", help="its address, or all")
    args = parser.parse_args(argv)

    block = {"auracast": "Auracast", "receiver": "BluetoothReceiver", "transmitter": "BluetoothTransmitter"}.get(args.cmd)
    todo = settings(block, args.settings) if block and args.settings != ["choices"] else []
    if args.cmd == "unpair" and args.address != "all":
        try:
            args.address = address(args.address)
        except ValueError as e:
            sys.exit(f"unpair: {e}, or all")

    host, _, port = args.device.strip().partition(":")
    try:
        s = Session(host, int(port) if port.isdigit() else OCA_PORT)
        if args.cmd == "status":
            for show in (show_bluetooth, show_auracast, show_receiver, show_transmitter):
                show(s)
        elif args.cmd == "name":
            if args.name is None:
                print(shown(s.get("Bluetooth", "Name")))
            else:
                s.set("Bluetooth", "Name", args.name)
        elif block and args.settings == ["choices"]:
            for word, (role, conv, *_fixed) in SETTINGS[block].items():
                if conv is Choice:
                    names = s.names(block, role)
                    print(f"{word}: " + (", ".join(f"{i} {n!r}" for i, n in enumerate(names)) if names else
                                         "a number (this device does not name the values)"))
        elif block:
            for role, value in todo:
                s.set(block, role, value)
            if not todo:
                {"auracast": show_auracast, "receiver": show_receiver, "transmitter": show_transmitter}[args.cmd](s)
        elif args.cmd == "scan":
            results(s) if args.results else scan(s)
        elif args.cmd == "unpair":
            s.set("Bluetooth", "Unpair", args.address)
    except OSError as e:
        sys.exit(f"{args.device}: {e}")
