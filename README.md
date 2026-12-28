# aes67ctrl

Remote control over AES70 / OCP.1 for the devices of the OpenAudioFPGA and
AES67 projects:

- S32 / DL32 / S16 stage boxes with the OpenStagebox firmware,
- AES67 nodes with the Zephyr firmware of the AES67 project (FPGA boards with
  or without an analog card, ESP32-S31, ...).

The devices are found with mDNS (`_oca._tcp`). One matrix patches the inputs
of all devices to the outputs of all devices, and sets up the AES67 streams
that takes. Further pages belong to one device: its routing, preamps and
meters, streams, DSP, and everything else it has as plain AES70 values.
The top of [aes67ctrl.py](aes67ctrl.py) describes all of it.

## Download

Every [release](../../releases) has the program packed with everything it
needs, nothing has to be installed:

| File | System |
|---|---|
| `aes67ctrl-linux-x86_64.tar.gz` | Linux, one executable |
| `aes67ctrl-macos-arm64.zip` | macOS 13 or later, Apple Silicon |
| `aes67ctrl-macos-x86_64.zip` | macOS 13 or later, Intel |

The macOS app is not signed with a developer ID, so macOS refuses to open it
after a download. Take the quarantine mark off once:

    xattr -dr com.apple.quarantine aes67ctrl.app

## Use

    aes67ctrl [-n] [host[:port] ...]

All devices found are connected; more can be given as arguments or typed in
under the list of devices at the right. `-n`: no mDNS, only the devices given.

    aes67ctrl bt host[:port] command ...

Bluetooth audio of an ESP32-S31 node from the command line, `aes67ctrl bt -h`
has the commands. In the macOS app the executable is
`aes67ctrl.app/Contents/MacOS/aes67ctrl`.

## From source

    pip install -r requirements.txt
    python3 aes67ctrl.py

Needs Python 3.12 or later and PyQt6; the meters also need numpy.

## Build

    pip install -r requirements.txt pyinstaller
    pyinstaller aes67ctrl.spec

makes `dist/aes67ctrl`, on macOS `dist/aes67ctrl.app`, for the system it runs
on. GitHub Actions does this for Linux and both kinds of Mac on every push
([build.yml](.github/workflows/build.yml)); a tag `v*` makes a release out of
the result.

## License

GPL-3.0, see [LICENSE](LICENSE).
