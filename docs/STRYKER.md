# wifit3 in Stryker's terminal (the UML guest)

StrykerOSS (Android pentest suite) runs a Debian trixie arm64 rootfs inside a **user-mode Linux
(UML) guest**, mounted at `/data/local/stryker/release`. Its built-in terminal drops you straight
into that guest as root. This fork makes wifit3 usable there.

## Why plain wifit3 fails there

`SetupLinux` (what upstream does on any Linux) builds one shell command:

```sh
install -m 0644 <tmp> /etc/modprobe.d/wifit3-<chip>.conf \
  && udevadm control --reload-rules \
  && (modprobe -r <module> 2>/dev/null || true)
```

In the guest that dies with **"Couldn't install the udev rule + blocklist (exit 1)"**, for two
independent reasons:

| Step | Why it fails in the guest |
|---|---|
| `udevadm control --reload-rules` | Stryker boots no `systemd-udevd`, so there is no `/run/udev/control` socket to talk to → exit 1, and `&&` aborts the chain |
| `blacklist <module>` + `modprobe -r` | the wireless drivers are **built into the guest kernel** (`CONFIG_MT7601U=y` is in Stryker's `build-uml.sh` required list), so they cannot be unloaded or blacklisted — those files are a no-op |

There is also no `pkg`: the guest is **Debian**, so the package manager is `apt`.

## What this fork does instead

The one knob a built-in driver respects is USB bus autoprobe:

```sh
echo 0 > /sys/bus/usb/drivers_autoprobe    # before the card is attached
```

With autoprobe off, the guest kernel enumerates a freshly attached card **with no driver bound**,
which is the cold state wifit3's userland drivers want. The price is that nobody selects a USB
configuration either, so the device has no interfaces and `claim_interface` raises `ENOENT`
(upstream's `_usb_fault_message` names exactly that: *"it enumerates without an interface"*).
So the same step writes the configuration:

```sh
echo 1 > /sys/bus/usb/devices/<busid>/bConfigurationValue
```

`src/wifit3/setup/stryker.py` implements that as `SetupStryker`, and
`DeviceManager._connect_and_attach` repeats the configuration write on every bring-up (a card
detached and re-attached by the app comes back unconfigured).

## Setup

In the **Stryker terminal** (you are root inside the guest):

```sh
curl -fsSL https://raw.githubusercontent.com/Milor123/wifit3-stryker/stryker-port/stryker/w3 -o /root/w3
chmod +x /root/w3
```

The tooling and this fork live in the repo; the guest needs a venv:

```sh
cd /root && git clone -b stryker-port https://github.com/Milor123/wifit3-stryker.git
/root/wifit3-stryker/stryker/w3 setup      # apt-get install python3-venv, create /root/.w3venv, pip install -e .
```

## Order of operations (the order matters)

```sh
w3 cold        # 1. autoprobe off — BEFORE the card is attached
```

2. In the app: open the **Wi-Fi** screen so Stryker attaches the adapter to the guest. It fails at
   the interface step (*no wlan0*): expected, the card has no driver.
3. Back in the terminal:

```sh
w3 fix         # select the USB configuration; interfaces appear, still no kernel driver
w3 run         # wifit3 sees a cold, configured card and its own bring-up runs
```

Undo, so Stryker's own modules get the adapter back:

```sh
w3 restore     # autoprobe back on; detach/re-attach the card so mt7601u binds it again
```

## Commands

| Command | What it does |
|---|---|
| `w3 setup` | one-time: `apt-get install python3-venv libusb-1.0-0`, venv at `/root/.w3venv`, `pip install -e .` |
| `w3 diag` | full dump (sysfs, lsusb, `ip link`, dmesg, wifit3 log) to `/root/wifit3-diag.txt`, plus a copy in the app's shared folder (`/sdcard/Stryker/wifit3-diag.txt`) |
| `w3 cold` | `autoprobe = 0`; prints what to do next |
| `w3 fix` | writes `bConfigurationValue = 1` on an attached, unconfigured card; warns if a driver is still bound |
| `w3 run` | runs wifit3 from this fork |
| `w3 restore` | `autoprobe = 1` |

## Notes

- A guest **reboot resets autoprobe to 1**. Re-run `w3 cold` and re-attach the card.
- The card must be attached **after** `w3 cold`, otherwise the kernel driver grabs it first and
  wifit3 sees a warm card.
- `w3 run` runs from source, so this fork takes effect. The published
  `wifit3-linux-arm64` PyInstaller binary cannot be patched.
- Validated on an MT7601U (`148f:7601`, TP-Link TL-WN727N v4) over USB-OTG on a Pixel 8 Pro.
  Other chipsets are untested here, but the autoprobe + configuration dance is chipset-agnostic.
- Not to be confused with the Termux port: that one replaces the USB transport with a `termux-usb`
  file descriptor, which does not exist inside the guest (the guest has real `/dev/bus/usb` and root).
