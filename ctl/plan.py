"""The AES67 streams for a patch of the whole network. No Qt and no devices in here: plain data in, a list of
changes out (network.py reads the one from the devices and makes the other on them).

A patch is {(device, output): (device, source)}: what plays where. connections() reads it from the streams
and routes the devices have; plan() says what to change so that they carry another patch.

A device is described by a dict (Box.net_info() / Node.net_info() plus what network.py adds):

  name      for messages
  rate      sample rate
  tx        per TX slot None (free) or {"dest": group, "spp": samples per packet,
            "src": [source or None per channel]} - None for a channel that is none of the device's sources
  rx        per RX slot None (free) or {"addr": (group, port), "feeds": [[outputs] per channel]}
  routes    {output: source} patched inside the device
  groups    per TX slot the group address a new stream in it gets
  outs      {output: name}
  local     the device can patch an own source to an own output without a stream
  drop      it can receive a stream and leave channels of it out (stage box: RX channels nothing is routed from)
  fan       it can play one received channel on several outputs
  spp       samples per packet it insists on, or None
  rx_channels, "ids" in rx: the stage box has so many RX channels for all its streams; ids are the ones of a
            received stream

How the streams are made:

  - A source is sent once, however many devices play it: they all subscribe the stream it is in.
  - Sources go into as few streams as possible, of up to eight channels. A new source joins a stream of its
    device that has room, first one its receivers have already, so streams grow rather than multiply.
  - A device that cannot leave channels out (node) only gets streams of which it plays every channel. So the
    channels of one stream all have the same receivers of that kind; where that no longer holds after a
    change, the smaller part moves to another stream.
  - Only streams are changed of which every channel is in the patch ("ours"). Any other stream (the 8-channel
    streams a stage box sends from power-on, one somebody set up by hand) stays as it is: who can leave
    channels out subscribes it for the sources it has, nobody adds or takes away channels. Such a stream
    is only switched off if its device has no TX slot left for a stream that is needed and no device here
    receives it.
  - What is there stays where it is: channels keep their place in a stream, streams their slot and address,
    so a change interrupts as little as possible. Growing or shrinking a stream does interrupt it for its
    receivers. repack=True drops that and packs all our streams anew.
"""
from collections import Counter

RTP_PORT = 5004
STREAM_CHANNELS = 8


class Refused(Exception):
    """The patch cannot be had; the text says why."""


def carriers(devs):
    """{(group, port): (device, TX slot)} of the streams the devices send."""
    sent = {}
    for a in sorted(devs):
        for slot, t in enumerate(devs[a]["tx"]):
            if t:
                sent.setdefault((t["dest"], RTP_PORT), (a, slot))
    return sent


def connections(devs):
    """The patch the devices carry: {(device, output): (device, source)}."""
    sent, con = carriers(devs), {}
    for b in sorted(devs):
        for out, src in devs[b]["routes"].items():
            con[(b, out)] = (b, src)
        for r in devs[b]["rx"]:
            if r and r["addr"] in sent:
                a, slot = sent[r["addr"]]
                for src, outs in zip(devs[a]["tx"][slot]["src"], r["feeds"]):
                    if src is not None:
                        con.update(((b, out), (a, src)) for out in outs)
    return con


def plan(devs, new, repack=False):
    """What to change for the patch `new`. Returns lists, to be done in this order:
      clear   (device, output)                    nothing plays there any more
      tx_off  (device, slot)
      rx_off  (device, slot)
      tx      (device, slot, group, [(source, place in the stream so far or None)], samples per packet)
      rx      (device, slot, (group, port), [([outputs], place in the map so far or None)], samples per packet,
               sending device, its slot)
      routes  (device, output, source)            inside a device
      notes   texts for the user
    Raises Refused."""
    old, sent = connections(devs), carriers(devs)
    todo = {"clear": [], "tx_off": [], "rx_off": [], "tx": [], "rx": [], "routes": [], "notes": []}

    def inside(a, b):
        return a == b and devs[b]["local"]

    def out_name(b, out):
        return f"{devs[b]['name']} {devs[b]['outs'].get(out, out)}"

    need, was = {}, {}              # device -> source -> receiver -> [outputs];  device -> sources sent so far
    for (b, out), (a, src) in sorted(new.items()):
        if inside(a, b):
            if old.get((b, out)) != (a, src):
                todo["routes"].append((b, out, src))
            continue
        if devs[a]["rate"] != devs[b]["rate"]:
            raise Refused(f"{devs[a]['name']} runs at {devs[a]['rate']} Hz, {devs[b]['name']} at {devs[b]['rate']} Hz")
        need.setdefault(a, {}).setdefault(src, {}).setdefault(b, []).append(out)
    for (b, out), (a, src) in sorted(old.items()):
        if not inside(a, b):
            was.setdefault(a, set()).add(src)
        if (b, out) not in new:
            todo["clear"].append((b, out))

    for b, d in devs.items():       # what a receiver cannot do
        if d["fan"]:
            continue
        for srcs in need.values():
            for rcv in srcs.values():
                if len(rcv.get(b, [])) > 1:
                    raise Refused(f"{d['name']} can play a channel on one output only "
                                  f"(it is on {d['outs'].get(rcv[b][0], rcv[b][0])})")
        busy = {out for r in d["rx"] if r for outs in r["feeds"] for out in outs if (b, out) not in old}
        for (b2, out) in new:
            if b2 == b and out in busy:
                raise Refused(f"{out_name(b, out)} plays a stream that is not part of this patch – "
                              "unsubscribe it on the pages of the device first")

    # ---- the streams every device sends
    home = {}                       # (device, source) -> the stream it is in
    for a in sorted(set(need) | set(was)):
        d, srcs = devs[a], need.get(a, {})
        used = was.get(a, set()) | set(srcs)
        hard = {src: frozenset(b for b in rcv if not devs[b]["drop"]) for src, rcv in srcs.items()}
        bins = [{"slot": slot, "dest": t["dest"], "spp": t["spp"], "was": t, "hard": None,
                 "ch": [(src, i) for i, src in enumerate(t["src"])], "ours": all(src in used for src in t["src"])}
                for slot, t in enumerate(d["tx"]) if t]
        here = {}

        def receivers(stream):
            return {b for src, _pos in stream["ch"] if src in srcs for b in srcs[src]}

        for stream in sorted(bins, key=lambda x: not x["ours"]):            # ours first
            if not stream["ours"]:                  # as it is, for who can leave the other channels out
                for src, _pos in stream["ch"]:
                    if (src in srcs and src not in here and not hard[src]
                            and all(devs[b]["spp"] in (None, stream["spp"]) for b in srcs[src])):
                        here[src] = stream
                continue
            keep = []
            for src, pos in () if repack else stream["ch"]:
                if src in srcs and src not in here and all(s != src for s, _p in keep):
                    keep.append((src, pos))
            kinds = Counter(hard[src] for src, _pos in keep)
            first = {}
            for i, (src, _pos) in enumerate(keep):
                first.setdefault(hard[src], i)
            stream["hard"] = max(kinds, key=lambda k: (kinds[k], -first[k])) if keep else None
            stream["ch"] = [(src, pos) for src, pos in keep if hard[src] == stream["hard"]]
            here.update((src, stream) for src, _pos in stream["ch"])

        # Streams of ours that lost all their channels give their slot and address to new ones: to the one
        # that has most of what they sent (after a repack that is the same stream again, where nothing is to gain).
        spare = [x for x in bins if x["ours"] and not x["ch"]]
        bins = [x for x in bins if x not in spare]
        fresh = []
        for src in sorted((s for s in srcs if s not in here), key=lambda s: (sorted(hard[s]), sorted(srcs[s]), s)):
            rcv = set(srcs[src])
            fits = [x for x in bins + fresh if x["ours"] and len(x["ch"]) < STREAM_CHANNELS and x["hard"] == hard[src]]
            if fits:
                stream = max(fits, key=lambda x: (rcv <= receivers(x), len(rcv & receivers(x)), len(x["ch"]), -fits.index(x)))
            else:
                stream = {"slot": None, "dest": None, "spp": max(d["rate"] // 1000, 1), "was": None, "hard": hard[src],
                          "ch": [], "ours": True}
                fresh.append(stream)
            stream["ch"].append((src, None))
            here[src] = stream
        free = [slot for slot, t in enumerate(d["tx"]) if not t]
        for stream in fresh:
            mine = {src for src, _pos in stream["ch"]}
            if spare:
                gave = max(spare, key=lambda x: (len(mine & set(x["was"]["src"])), -x["slot"]))
                spare.remove(gave)
                stream.update(slot=gave["slot"], dest=gave["dest"], was=gave["was"])
            elif free:
                stream.update(slot=free[0], dest=d["groups"][free.pop(0)])
            else:
                idle = [x for x in bins if not x["ours"] and all(x is not y for y in here.values())
                        and not any(r and r["addr"] == (x["dest"], RTP_PORT) for o in devs.values() for r in o["rx"])]
                if not idle:
                    raise Refused(f"{d['name']} has no TX slot left for another stream")
                gone = max(idle, key=lambda x: x["slot"])
                bins.remove(gone)
                stream.update(slot=gone["slot"], dest=d["groups"][gone["slot"]])
                todo["tx_off"].append((a, gone["slot"]))
                todo["notes"].append(f"{d['name']}: TX {gone['slot'] + 1} ({gone['dest']}) had no receiver here and "
                                     "was switched off for a stream of the patch")
        todo["tx_off"] += [(a, x["slot"]) for x in spare]
        bins += fresh

        for stream in bins:
            if not stream["ours"]:
                continue
            t = stream["was"]
            if t:                                   # a channel that is in the stream already stays where it is
                stream["ch"] = [(src, t["src"].index(src) if pos is None and src in t["src"] else pos)
                                for src, pos in stream["ch"]]
                stream["ch"].sort(key=lambda x: (x[1] is None, x[1] or 0))
            want = {devs[b]["spp"] for b in receivers(stream)} - {None}
            if len(want) > 1:
                raise Refused(f"the receivers of a stream of {d['name']} want different packet sizes")
            spp = want.pop() if want else stream["spp"]
            if not t or [src for src, _pos in stream["ch"]] != t["src"] or spp != t["spp"]:
                todo["tx"].append((a, stream["slot"], stream["dest"], stream["ch"], spp))
            stream["spp"] = spp
        home.update(((a, src), stream) for src, stream in here.items())

    # ---- the streams every device receives
    wanted = {}                     # receiver -> {(sender, its slot): stream}
    for (a, src), stream in home.items():
        for b in need[a][src]:
            wanted.setdefault(b, {})[(a, stream["slot"])] = stream
    for b in sorted(devs):
        d, mine = devs[b], wanted.get(b, {})
        slots, in_use = {}, set()   # address -> RX slot;  slots something of the patch came through so far
        for s, r in enumerate(d["rx"]):
            if not r:
                continue
            slots.setdefault(r["addr"], s)
            if r["addr"] in sent:
                a, ts = sent[r["addr"]]
                if any(src is not None and outs for src, outs in zip(devs[a]["tx"][ts]["src"], r["feeds"])):
                    in_use.add(s)
        take, more = {}, []         # RX slot -> (sender, stream);  streams that need a slot
        for key in sorted(mine):
            stream = mine[key]
            s = slots.get((stream["dest"], RTP_PORT)) if stream["was"] else None
            if s is None or s in take:
                more.append((key[0], stream))
            else:
                take[s] = (key[0], stream)
        closing = sorted(in_use - set(take))
        todo["rx_off"] += [(b, s) for s in closing]
        free = [s for s, r in enumerate(d["rx"]) if not r] + closing
        for a, stream in more:
            if not free:
                raise Refused(f"{d['name']} has no RX slot left for another stream")
            take[free.pop(0)] = (a, stream)

        channels = sum(len(set(r.get("ids", ()))) for s, r in enumerate(d["rx"])       # stage box: the RX
                       if r and s not in take and s not in closing)                     # channels all of this takes
        for s in sorted(take):
            a, stream = take[s]
            r, addr = d["rx"][s], (stream["dest"], RTP_PORT)
            same = bool(r) and r["addr"] == addr and bool(stream["was"])
            entries = []
            for src, pos in stream["ch"]:
                pos = pos if same and pos is not None and pos < len(r["feeds"]) else None
                outs = sorted(need[a][src].get(b, [])) if home.get((a, src)) is stream else []     # from one stream only
                if src is None and pos is not None:
                    outs = sorted(r["feeds"][pos])          # whatever it is, it stays
                entries.append((outs, pos))
            if not d["drop"] and any(len(outs) != 1 for outs, _pos in entries):
                raise Refused(f"{d['name']} would have to leave out channels of a stream of {devs[a]['name']}")
            # channels that stay keep their RX channel, every new one that plays takes one, and the new ones
            # nothing plays share one (with one that is there, if there is one): Box.net_rx()
            stay = [(outs, r["ids"][pos]) for outs, pos in entries if pos is not None and "ids" in r]
            come = [outs for outs, pos in entries if pos is None]
            shared = [c for _outs, c in stay]      # one that plays now leaves the channel it shared
            channels += (len({c for _outs, c in stay}) + sum(1 for outs, c in stay if outs and shared.count(c) > 1)
                         + sum(1 for outs in come if outs)
                         + (any(not outs for outs in come) and all(outs for outs, _c in stay)))
            if not (same and len(entries) == len(r["feeds"])
                    and all(pos == i and outs == sorted(r["feeds"][i]) for i, (outs, pos) in enumerate(entries))):
                todo["rx"].append((b, s, addr, entries, stream["spp"], a, stream["slot"]))
        if d["rx_channels"] and channels > d["rx_channels"]:
            raise Refused(f"{d['name']} has not enough RX channels for these streams")
    return todo


def streams(devs):
    """For a list of what is on the network: [(device, slot, tx, [receiving devices])] of all streams sent."""
    out = []
    for (group, port), (a, slot) in sorted(carriers(devs).items(), key=lambda x: x[1]):
        rcv = sorted(b for b, d in devs.items() if any(r and r["addr"] == (group, port) for r in d["rx"]))
        out.append((a, slot, devs[a]["tx"][slot], rcv))
    return out
