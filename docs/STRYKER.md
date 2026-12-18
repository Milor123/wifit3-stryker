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
git clone https://github.com/Milor123/wifit3-stryker.git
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

## Every session, not just the first time

**Closing the app (or rebooting the guest) resets autoprobe to 1 and leaves the card attached.**
From then on the guest kernel owns it, and wifit3 cannot initialise it. The fix is the same dance
every time, and the replug is not optional — `echo 0` only governs the *next* enumeration, so a
card that is already attached stays warm:

```sh
w3 cold          # autoprobe off
#   -> UNPLUG the OTG adapter (or detach/re-attach it in the Stryker app)
#   -> PLUG IT BACK IN and let the app pass it to the guest
w3 run
```

`w3 cold` detects that a card is already attached and says so explicitly, so the reminder is in
the command's own output, not just in this file. Forgetting the replug is the single most common
way this fails: the splash starts and the card never comes up.

## Order of operations

The short one, and the one that was actually used on the test device:

```sh
w3 run            # wifit3's splash, card not attached yet or already attached
```

- Attach the adapter in the Stryker app (its Wi-Fi screen) so Stryker passes it into the guest.
- In wifit3: select the card and press **START**. If the splash offers **Install**, take it — that
  is this fork's `SetupStryker` running (USB autoprobe off + a USB configuration write) instead of
  upstream's udev/modprobe one, which cannot work in the guest.
  (The Install button does that for you only when the button actually appears; the `w3 cold` +
  replug above is the version of the same step that does not depend on it.)
- Done.

That was the whole flow on a Pixel 8 Pro (Android 16, root via **KernelSU**, MT7601U dongle):
scan and a WPA handshake capture worked this way.

### When you do need the manual steps

`w3 cold` + `w3 fix` exist for cards that do not come up through the Install button, so try the
short path first and only fall back here:

```sh
./stryker/w3 cold        # autoprobe off — BEFORE the card is attached
```

1. In the app: open the **Wi-Fi** screen so Stryker attaches the adapter to the guest. If the
   kernel is not holding the card, the app fails at its interface step (*no wlan0*) — expected.
2. Back in the terminal:

```sh
./stryker/w3 fix         # select the USB configuration; interfaces appear, still no kernel driver
./stryker/w3 run         # wifit3 sees a cold, configured card and its own bring-up runs
```

Which one a card needs depends on the device, so treat this as the fallback, not the recipe.

Undo, if you took the manual route and want Stryker's own modules back:

```sh
./stryker/w3 restore     # autoprobe back on; detach/re-attach the card so mt7601u binds it again
```

## Commands

Once linked (`w3 setup` does it, `w3 path` redoes it) the command is just `w3`; otherwise it is
`./stryker/w3` from the checkout. `w3 path` symlinks `w3` into `/usr/local/bin` — the guest's
soft keyboard makes typing a full path painful, so `w3 path` is worth it.

| Command | What it does |
|---|---|
| `w3 setup` | one-time: sets the clock, `apt-get install python3-venv libusb-1.0-0 git`, venv, `pip install -e .`, then asks how you want to invoke it: `w3` on PATH, or `./stryker/w3` from the checkout |
| `w3 path` | symlink `w3` into `/usr/local/bin` (so the terminal only needs `w3 run`) |
| `w3 unpath` | remove that symlink |
| `w3 diag` | full dump (sysfs, lsusb, `ip link`, dmesg, wifit3 log) to `/root/wifit3-diag.txt`, plus a copy in the app's shared folder (`/sdcard/Stryker/wifit3-diag.txt`) |
| `w3 upload` | same dump, MACs and SSIDs masked, uploaded off the phone; prints a URL |
| `w3 clock` | set the guest clock from an HTTP `Date` header |
| `w3 cold` | `autoprobe = 0`, then prints the unplug/replug reminder and reports whether a card is already attached |
| `w3 fix` | writes `bConfigurationValue = 1` on an attached, unconfigured card; warns if a driver is still bound |
| `w3 run` | runs wifit3; if autoprobe is not off yet, **offers to do `cold` + the replug first** (see below) |
| `w3 restore` | `autoprobe = 1` |

### `w3 run` asks before running blind

Because closing the app leaves autoprobe at 1 with the card attached, `w3 run` checks the flag and
offers to fix it instead of letting wifit3 fail on a warm card:

```
autoprobe is 1
A card is already attached: the guest kernel owns it, and wifit3 cannot
initialise it. Taking it over needs autoprobe off AND a replug.
Do it now (w3 cold)? [Y/n]
```

Answering `n` runs wifit3 anyway (useful if you are about to do it by hand); answering Enter or
`y` sets autoprobe to 0, tells you to unplug and replug the OTG, and **waits for Enter** before
starting wifit3. With autoprobe already at 0 (the normal `w3 cold` flow) it asks nothing.

That `[Y/n]` is not cosmetic: wifit3's MT7601U driver **refuses** a card the kernel has already
probed (`_refuse_kernel_bound_chip`), because that probe initialises the chip and wifit3's
bring-up cannot undo it — RX would stay silent with no error anywhere. So a warm card is not
"try and see"; retrying only ever works after the card was unplugged and replugged.

## Notes

- **No `chmod` needed**: `stryker/w3` is committed with the executable bit (`git ls-files -s`
  shows `100755`). If a checkout lost it, `chmod +x stryker/w3` — or just run `bash stryker/w3`.
- The `w3` front end expects to live inside the checkout (it resolves the repo from its own
  path), which is why the setup above clones first instead of downloading just the script.
- `w3 run` runs from source, so this fork takes effect. The published
  `wifit3-linux-arm64` PyInstaller binary cannot be patched.
- The device used for the test had **Stryker's own OTG/USB adapter support already set up from
the app** (the app had installed/recognised the adapter before the terminal was involved).
  Wiring the adapter through the app first is what made it show up inside the guest, and the
  reporter of that run could not tell whether the app's own setup or the guest's enumeration did
  the work — so treat "set the adapter up once from Stryker's own UI" as part of the recipe.
- **Root manager: unverified.** The test device ran **KernelSU**, and whether `su`/root is needed
  for any of this was not isolated. Stryker itself requires a rooted device, and the guest is
  root regardless, so no conclusion is drawn here either way.
- A guest **reboot resets autoprobe to 1**. If you used `w3 cold`, re-run it and re-attach the
  card; the short path above does not depend on autoprobe being off.
- Validated on an MT7601U (`148f:7601`, TP-Link TL-WN727N v4) over USB-OTG on a Pixel 8 Pro
  (Android 16, root): scan, bring-up and a WPA handshake capture. Other chipsets are untested
  here, but the autoprobe + configuration dance is chipset-agnostic.
- Not to be confused with the Termux port: that one replaces the USB transport with a `termux-usb`
  file descriptor, which does not exist inside the guest (the guest has real `/dev/bus/usb` and root).
- A **Stryker guest reboot** also drops the venv only if you installed it somewhere outside the
  rootfs; `/root/.w3venv` and the checkout both survive, since they live in the same chroot that
  `/data/local/stryker/release` persists.
