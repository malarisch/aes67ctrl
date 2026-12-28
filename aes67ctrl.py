#!/usr/bin/env python3
"""Remote control over AES70 / OCP.1 for the devices of the OpenAudioFPGA and
AES67 projects:

  - S32 / DL32 / S16 with the OpenStagebox firmware,
  - AES67 nodes with the Zephyr firmware of the AES67 project (FPGA boards
    with or without an analog card, ESP32-S31, ...).

    aes67ctrl.py [-n] [host[:port] ...]

The devices are looked up with mDNS (_oca._tcp) and all of them are connected;
more can be given as arguments or typed in under the list of devices. -n: no mDNS,
only the devices given. Needs PyQt6; the meters also need numpy.

Network page: one matrix for the whole network, the inputs of all devices
against the outputs of all devices. A crosspoint patches an input to an
output, inside a stage box by its routing, from one device to another by an
AES67 stream that is set up on the one and subscribed on the other here. An
input is sent once however many devices play it, and inputs share streams of
up to eight channels as far as their receivers allow (ctl/plan.py has the
rules). The patch is not kept in this program: it is what the streams and
routes of the devices amount to.

Streams from elsewhere (a console, a PC) are sources too: the ones announced
with SAP, and the ones added by hand under the matrix of the Network page
(name, group[:port], channels, samples per packet) because nothing announces
them. They are columns of the Network matrix and of the matrix of every
device; a crosspoint subscribes the stream on that device. Those added by hand
are kept in the settings of this program until they are removed there.

The other pages belong to one device, the one chosen in the list at the right: its
routing matrix, preamps with input meters or the analog card, its AES67
streams, and everything else it has as plain AES70 values (clock, network,
Auracast card ...).

A device says what it is: its model tag and its root block are read after
connecting. The tag "AE67" or a "Routing" block that holds an OcaMatrix (the
local routing of the ESP32-S31 firmware) is a node, another "Routing" block
the stage box firmware.
The number of stream slots and of card channels is counted in the object
tree; the sizes of the stage box matrix and the channels of a node's AES67
core are what the device reports about its bitstream (AES70 "Build" objects).

Routing page of a device: columns are sources, rows destinations.

  Stage box: besides the A/D inputs (and the AES50 channels, if the bitstream
  has an AES50 core) the columns show the AES67 streams: those the box
  receives, and those found on the network through SAP. A crosspoint on a
  stream that is not received yet subscribes it first (a free RX slot and
  free RX channels of the box are chosen here), so streams can be patched
  without caring about RX channels.
  A box with MADI ports (Cyclone2 MADI board) has their inputs as the first
  columns and their outputs as rows, 64 per port, and a page "MADI": per port
  the state of the receiver (lock, channels, frame rate, errors, lock losses,
  optical module) and its settings (transmitter on, 56 / 64 channels, coaxial
  or optical input).

  Node: the firmware has no routing of its own, the streams are the patch. A
  TX stream takes its channels straight from the inputs of the AES67 core,
  a received stream plays straight on its outputs. So the rows are the
  outputs (fed by the channels of the received streams) and the channels of
  the TX streams (fed by the inputs). A received channel always plays on
  exactly one output: a crosspoint moves it there, and what played there
  before goes to the output that became free. A stream is unsubscribed on
  the Streams page.

Meters: this PC receives the TX streams of the chosen device itself. An input
has a meter while it is sent in an active TX stream (stage box: routed to a
channel of one).

A node with the audio engine (ESP32-S31) names its channels (ADC, DAC, USB)
and routes locally: on its Routing page an input on an output is a route
inside the device, added to what streams play there, several per output.
It can leave channels of a received stream out: a click on a crosspoint that
plays takes the channel away, and a stream of which nothing plays any more
is unsubscribed.
It also has a DSP page: per strip (ADC 1/2, DAC 1/2) the chain of gain, mute, polarity, filters, EQ, compressor, limiter,
FIR filter and delay, as cards in the order of the signal, and its frequency
response with a handle per filter (drag: frequency and gain, wheel: Q, double
click: on / off). "Store" keeps the chains over a restart of the device.

Everything is read back every two seconds, so changes made elsewhere show up
too. The stage box keeps routing and preamp settings as text objects of eight
values each (docs/README.md, AES70 object table).

Bluetooth audio of a node (ESP32-S31: Auracast transmitter, A2DP receiver and
transmitter) is on the Device page as the blocks Auracast, Bluetooth,
Bluetooth Receiver and Bluetooth Transmitter; its channels are inputs and
outputs "BT 1" / "BT 2" of the matrix while a Bluetooth feature is on. The
same without the window, one command for one device:

    aes67ctrl.py bt host[:port] status
    aes67ctrl.py bt host[:port] name [<name>]
    aes67ctrl.py bt host[:port] auracast [on | off | name <n> | code <c>|none |
                                       preset <0-4|48_2_1 ..> |
                                       channels <mono|stereo|left|right> |
                                       id <random|0x123456> | pd <us> ...]
    aes67ctrl.py bt host[:port] receiver [on | off | discoverable on|off | disconnect]
    aes67ctrl.py bt host[:port] transmitter [on | off | connect <address>|none | disconnect]
    aes67ctrl.py bt host[:port] scan [results]
    aes67ctrl.py bt host[:port] unpair <address>|all

(aes67ctrl.py bt -h has the details; several settings can follow auracast,
receiver and transmitter.)

The code is in ctl/:
  oca.py      the OCP.1 session
  net.py      mDNS, SAP, levels of RTP streams
  widgets.py  matrix, channel strips, the look
  devices.py  the two firmwares: what they have and how it is changed
  dsp.py      signal processing of a node: its chains, their frequency response
  dsppage.py  the DSP page
  link.py     one device: session, what it is, polling
  plan.py     the streams for a patch of the whole network
  network.py  all devices and the Network page
  bt.py       the Bluetooth commands of the command line
  window.py   the window
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # also when started with python3 -I

if __name__ == "__main__":
    if sys.argv[1:2] == ["bt"]:
        from ctl.bt import main as bt
        bt(sys.argv[2:])
    else:
        from ctl.window import main
        main()
