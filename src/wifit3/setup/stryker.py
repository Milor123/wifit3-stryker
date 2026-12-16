"""Stryker/UML guest setup: hand a wireless card to userland without udev or modprobe.

Stryker runs a Debian rootfs in a user-mode Linux guest whose kernel has the wireless USB
drivers **built in** (``CONFIG_MT7601U=y`` and friends, see the app's ``build-uml.sh``). That
breaks both halves of :class:`~wifit3.setup.linux.SetupLinux`:

* a built-in module cannot be unloaded (``modprobe -r`` fails) and cannot be blacklisted
  (``/etc/modprobe.d`` is consulted by modprobe, which never runs for an in-tree symbol), so
  the blacklist is a no-op;
* the guest runs no ``systemd-udevd``, so ``udevadm control --reload-rules`` exits 1 and the
  chained shell command that :func:`~wifit3.setup.linux.install_rule` builds dies with it.

What a built-in driver *does* respect is USB bus autoprobe. With
``/sys/bus/usb/drivers_autoprobe`` set to 0 the guest kernel enumerates a freshly attached
card **without binding a driver to it**, which is exactly the cold state wifit3's userland
drivers want. The price is that nobody sets the device configuration either, and the MT7601U
transport claims interface 0 without calling ``set_configuration`` (upstream expects the
kernel to have done it). So the same step also writes ``bConfigurationValue`` on the new
device, which is what turns "enumerates without an interface" back into a usable card.

The guest is always root, so there is no permission half to this: no udev rule, no elevator.
Undo is the reverse two writes; the card returns to the kernel driver on the next detach and
attach.
"""
from __future__ import annotations

import errno
import logging
import os
import time
from pathlib import Path

import usb.core

from wifit3.models import DeviceID
from wifit3.setup import SetupTarget, target_for_vidpid
from wifit3.setup.base import Prompter, Setup, SetupResult

logger = logging.getLogger(__name__)

# Sysfs paths, module constants so tests can repoint them at a fixture tree.
SYSFS_USB = Path("/sys/bus/usb/devices")
AUTOPROBE = Path("/sys/bus/usb/drivers_autoprobe")

# A device whose configuration was just written needs a moment before its interfaces exist.
CONFIGURE_WAIT_S = 2.0

_NO_DRIVER = ""

# Files the Stryker installer drops into the rootfs it boots; none of them exist on a plain
# Debian host, so they identify the guest without touching sysfs.
GUEST_MARKERS = (
    "/usr/local/lib/stryker/systemctl",
    "/usr/local/sbin/stryker-guest-init",
    "/host/usb-attach.sh",
)

def _read(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def _write(path: Path, value: str) -> bool:
    try:
        path.write_text(f"{value}\n")
        return True
    except OSError as exc:
        logger.warning("stryker setup: cannot write %s: %s", path, exc)
        return False


def is_stryker_guest() -> bool:
    """True inside Stryker's UML guest: the app's rootfs markers and hostfs share.

    Stryker installs its own shims into the Debian rootfs it boots (``/usr/local/lib/stryker``
    and the guest init) and sets the hostname, so a plain Debian host never matches. The
    environment override keeps the path testable and lets a user force it.
    """
    if os.environ.get("WIFIT3_STRYKER_GUEST") == "1":
        return True
    if any(os.path.exists(marker) for marker in GUEST_MARKERS):
        return True
    try:
        return Path("/etc/hostname").read_text().strip() == "stryker"
    except OSError:
        return False


def is_stryker_guest() -> bool:
    """True inside Stryker's UML guest: the app's rootfs markers and hostfs share.

    Stryker installs its own shims into the Debian rootfs it boots (``/usr/local/lib/stryker``
    and the guest init) and sets the hostname, so a plain Debian host never matches. The
    environment override keeps the path testable and lets a user force it.
    """
    if os.environ.get("WIFIT3_STRYKER_GUEST") == "1":
        return True
    if any(os.path.exists(marker) for marker in GUEST_MARKERS):
        return True
    try:
        return Path("/etc/hostname").read_text().strip() == "stryker"
    except OSError:
        return False


def autoprobe() -> bool | None:
    """The current usb autoprobe flag, or None when the guest exposes no such knob."""
    raw = _read(AUTOPROBE)
    return None if raw == "" else raw == "1"


def set_autoprobe(on: bool) -> bool:
    """Turn usb bus autoprobe on or off. False when the flag could not be written."""
    if not AUTOPROBE.exists():            # never create a fake sysfs knob
        return False
    if not _write(AUTOPROBE, "1" if on else "0"):
        return False
    return autoprobe() is bool(on)


def matching_dirs(ids) -> list[Path]:
    """Every sysfs USB device directory whose idVendor:idProduct is one of ``ids``."""
    if not SYSFS_USB.is_dir():
        return []
    want = {(f"{v:04x}", f"{p:04x}") for v, p in ids}
    out: list[Path] = []
    try:
        candidates = sorted(SYSFS_USB.iterdir())
    except OSError:
        return []
    for d in candidates:
        if (_read(d / "idVendor").lower(), _read(d / "idProduct").lower()) in want:
            out.append(d)
    return out


def bound_driver(ids) -> str:
    """The sysfs driver bound to one of the card's interfaces, or ``""`` when none is.

    Ground truth for "this card still belongs to a kernel driver": the same question
    :func:`wifit3.setup.linux.kernel_driver_bound` answers on a normal Debian host, read the
    only way this guest can answer it.
    """
    for d in matching_dirs(ids):
        for intf in sorted(d.glob(f"{d.name}:*")):
            link = intf / "driver"
            try:
                if link.is_symlink():
                    return os.path.basename(os.readlink(link))
            except OSError:
                continue
    return _NO_DRIVER


def configured(ids) -> bool:
    """True when at least one matching device has a configuration selected (interfaces exist)."""
    for d in matching_dirs(ids):
        if _read(d / "bConfigurationValue") not in ("", "0"):
            return True
    return False


def configure(ids) -> bool:
    """Select configuration 1 on every matching device that has none.

    This is the step the guest kernel skips while autoprobe is off. ``bConfigurationValue`` is
    the usbcore sysfs knob that does the same thing as ``usb_set_configuration``: after the
    write the device's interfaces and endpoints exist and libusb can claim interface 0.
    """
    changed = False
    for d in matching_dirs(ids):
        if _read(d / "bConfigurationValue") not in ("", "0"):
            continue
        if _write(d / "bConfigurationValue", "1"):
            changed = True
        else:
            logger.warning("stryker setup: %s would not take a configuration", d.name)
    if changed:
        time.sleep(CONFIGURE_WAIT_S)
    return changed


def active_configuration(ids) -> int | None:
    """The configuration libusb sees for the card, or None when the card is not openable.

    Uses pyusb/hand-rolled control transfers only, so a card wifit3 has already claimed can be
    inspected without disturbing the claim.
    """
    for d in matching_dirs(ids):
        bus, addr = _read(d / "busnum"), _read(d / "devnum")
        if not bus or not addr:
            continue
        try:
            dev = usb.core.find(bus=int(bus), address=int(addr))
            if dev is None:
                continue
            cfg = dev.get_active_configuration()
            return int(cfg.bConfigurationValue) if cfg is not None else None
        except usb.core.USBError as exc:
            logger.debug("stryker setup: %s/%s not inspectable: %s", bus, addr, exc)
        except ValueError:
            continue
    return None


class SetupStryker(Setup):
    """Stryker guest setup: no udev, no modprobe -- the usb autoprobe flag plus a configuration."""

    def requires_setup(self, device_id: DeviceID) -> bool:
        """True when a kernel driver holds the card (so a cold bring-up would collide)."""
        target = target_for_vidpid(device_id.vid, device_id.pid)
        if target is None:
            return False
        return bound_driver(target.ids) != _NO_DRIVER or not configured(target.ids)

    async def install(self, device_id: DeviceID, ui: Prompter) -> DeviceID | None:
        target = target_for_vidpid(device_id.vid, device_id.pid)
        if target is None:
            ui.error("Device setup", "This card isn't a supported chipset for setup.")
            return None

        from wifit3.ui.screens.confirm_install import ConfirmInstallDialog

        confirmed = await ui.ask(ConfirmInstallDialog(
            device_id.chipset,
            title="Wifit3 needs complete control of your wireless card",
            link_label="usb autoprobe",
            warning=(
                f"[bold $text-warning]Guest kernel setup for this card:[/bold $text-warning]\n"
                f"- Turns [bold]USB autoprobe[/bold] off, so the guest kernel does not bind its "
                f"built-in driver to the card.\n"
                f"- Configures the card so its interfaces exist for userland.\n"
                f"- [bold]The card stops working as usual[/bold]: no "
                f"[$text-warning]wlan0[/], no [$text-warning]iw[/], no "
                f"[$text-warning]wifi[/].\n"
                f"- [bold cyan]Reversible[/bold cyan]: Press "
                f"[white bold on red] x [/white bold on red] to [bold]restore the kernel driver"
                f"[/bold]."),
            verb="Take over",
            confirm_label="Install"))
        if not confirmed:
            return None

        ui.status(f"Taking over {device_id.chipset} from the guest kernel…")
        result = await self._install(target)
        if not result.ok:
            ui.error("Couldn't install the device rules", result.message)
            return None
        ui.status(result.message)
        return device_id

    async def _install(self, target: SetupTarget) -> SetupResult:
        if autoprobe() is None:
            return SetupResult(
                ok=False,
                message=f"The guest does not expose {AUTOPROBE}; it is not a kernel wifit3 "
                        f"cannot drive.")
        if not set_autoprobe(False):
            return SetupResult(
                ok=False,
                message=f"Could not turn USB autoprobe off (wrote {AUTOPROBE} but it did not "
                        f"take). The guest filesystem may be read-only.")
        if not configure(target.ids):
            return SetupResult(
                ok=False,
                message="Autoprobe is off, but the card did not take a configuration "
                        f"({SYSFS_USB}/…/bConfigurationValue). Detach and re-attach the card in "
                        "the Stryker app, then press START again.")
        driver = bound_driver(target.ids)
        if driver != _NO_DRIVER:
            return SetupResult(
                ok=False,
                message=f"Configuration written, but {driver} still holds the card. Detach and "
                        f"re-attach the card in the Stryker app (autoprobe is now off, so the "
                        f"kernel will not bind it again), then press START.")
        return SetupResult(
            ok=True, detail=str(AUTOPROBE),
            message="Autoprobe is off and the card is configured. Press START.")

    async def uninstall(self, device_id: DeviceID, ui: Prompter) -> SetupResult:
        target = target_for_vidpid(device_id.vid, device_id.pid)
        if target is None:
            return SetupResult(ok=False, message="This card isn't a supported chipset for setup.")
        if not set_autoprobe(True):
            return SetupResult(
                ok=False, detail=str(AUTOPROBE),
                message=f"Could not turn USB autoprobe back on ({AUTOPROBE}).")
        return SetupResult(
            ok=True, detail=str(AUTOPROBE),
            message="Autoprobe is back on. Detach and re-attach the card in the Stryker app so "
                    "the kernel driver binds it again.")
