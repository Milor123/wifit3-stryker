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

In the **Stryker terminal** (you are root inside the guest). Clone wherever you are comfortable:
the Stryker terminal opens in its own directory, not necessarily `/root`, and every command below
is relative to the checkout, so nothing here assumes a path.

```sh
git clone -b stryker-port https://github.com/Milor123/wifit3-stryker.git
cd wifit3-stryker
./stryker/w3 setup      # apt-get install python3-venv, create a venv, pip install -e .
```

One-time, ~2 min. It needs network (the guest reaches the internet through passt). `w3 setup`
first sets the guest clock, because Debian trixie verifies its archive with `sqv` and rejects
every signature while the clock is wrong (*"Signature ... was created after the --not-after
date"*) — Stryker's guest init sets no clock at all. `w3 clock` does that step on its own.

<details>
<summary>If `apt-get update` still complains about an unsigned repository</summary>

Check what the guest thinks the date is:

```sh
date -u
./stryker/w3 clock
```

If `w3 clock` cannot reach an HTTP `Date` header, the guest has no outbound network right now
(`ip -br link` should show `vec0` up), and the clock has to be set by hand:

```sh
date -u -s 'YYYY-MM-DD HH:MM:SS'
```

</details>

## Order of operations (the order matters)

```sh
./stryker/w3 cold        # 1. autoprobe off — BEFORE the card is attached
```

2. In the app: open the **Wi-Fi** screen so Stryker attaches the adapter to the guest. It fails at
   the interface step (*no wlan0*): expected, the card has no driver.
3. Back in the terminal:

```sh
./stryker/w3 fix         # select the USB configuration; interfaces appear, still no kernel driver
./stryker/w3 run         # wifit3 sees a cold, configured card and its own bring-up runs
```

Undo, so Stryker's own modules get the adapter back:

```sh
./stryker/w3 restore     # autoprobe back on; detach/re-attach the card so mt7601u binds it again
```

### The other way in: the Install button

If the card is attached *before* `w3 cold`, the guest kernel binds its built-in driver and the
card is warm. Then wifit3's splash will offer **Install**, which shows
*"Configuration written, but mt7601u still holds the card. Detach and re-attach the card in the
Stryker app…"* — do that, press **START**. Both routes end in the same place; the explicit
`cold` + `fix` order avoids the extra detach.

## Commands

All commands are `./stryker/w3 <command>` from the checkout (or put `stryker/` on `PATH`).

| Command | What it does |
|---|---|
| `w3 setup` | one-time: sets the clock, `apt-get install python3-venv libusb-1.0-0 git`, venv, `pip install -e .` |
| `w3 diag` | full dump (sysfs, lsusb, `ip link`, dmesg, wifit3 log) to `/root/wifit3-diag.txt`, plus a copy in the app's shared folder (`/sdcard/Stryker/wifit3-diag.txt`) |
| `w3 upload` | same dump, MACs and SSIDs masked, uploaded off the phone; prints a URL |
| `w3 clock` | set the guest clock from an HTTP `Date` header |
| `w3 cold` | `autoprobe = 0`; prints what to do next |
| `w3 fix` | writes `bConfigurationValue = 1` on an attached, unconfigured card; warns if a driver is still bound |
| `w3 run` | runs wifit3 from this fork |
| `w3 restore` | `autoprobe = 1` |

## Notes

- **No `chmod` needed**: `stryker/w3` is committed with the executable bit (`git ls-files -s`
  shows `100755`). If a checkout lost it, `chmod +x stryker/w3` — or just run `bash stryker/w3`.
- The `w3` front end expects to live inside the checkout (it resolves the repo from its own
  path), which is why the setup above clones first instead of downloading just the script.
- A guest **reboot resets autoprobe to 1**. Re-run `w3 cold` and re-attach the card.
- The card must be attached **after** `w3 cold`, otherwise the kernel driver grabs it first and
  wifit3 sees a warm card.
- `w3 run` runs from source, so this fork takes effect. The published
  `wifit3-linux-arm64` PyInstaller binary cannot be patched.
- Validated on an MT7601U (`148f:7601`, TP-Link TL-WN723N/N v4) over USB-OTG on a Pixel 8 Pro
  (Android 16, root): scan, bring-up and a WPA handshake capture. Other chipsets are untested
  here, but the autoprobe + configuration dance is chipset-agnostic.
- Not to be confused with the Termux port: that one replaces the USB transport with a `termux-usb`
  file descriptor, which does not exist inside the guest (the guest has real `/dev/bus/usb` and root).
- A **Stryker guest reboot** also drops the venv only if you installed it somewhere outside the
  rootfs; `/root/.w3venv` and the checkout both survive, since they live in the same chroot that
  `/data/local/stryker/release` persists.
