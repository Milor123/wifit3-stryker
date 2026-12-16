#!/usr/bin/env python3
"""Standalone check for wifit3.setup.stryker — stdlib only, no pytest, no hardware.

Why it exists: the real unit tests (tests/setup/test_stryker.py) need pytest plus a POSIX
filesystem with colon-named interface dirs and driver symlinks, so they skip on Windows. This
script exercises the same logic against a real tmp sysfs tree using nothing but stdlib, which is
what the Stryker guest has before `w3 setup` installs anything else.

Run it in the guest:   python3 stryker/verify-logic.py
Exit code 0 = all checks pass.
"""
import asyncio
import importlib
import os
import sys
import tempfile
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO / "src"))

if not hasattr(os, "getuid"):
    sys.exit("this check needs a POSIX filesystem (colon-named sysfs dirs + symlinks)")

# pyusb is only used by active_configuration(), which needs real hardware; stub it out.
usb = types.ModuleType("usb")
core = types.ModuleType("usb.core")


class USBError(Exception):
    pass


core.USBError = USBError
core.find = lambda **k: None
usb.core = core
sys.modules["usb"] = usb
sys.modules["usb.core"] = core

st = importlib.import_module("wifit3.setup.stryker")   # noqa: E402
from wifit3.models import DeviceID                       # noqa: E402
from wifit3.setup import SetupTarget                     # noqa: E402

IDS = ((0x148F, 0x7601),)
TARGET = SetupTarget(key="mt7601u", description="MediaTek MT7601U", ids=IDS,
                     module_hints=("mt7601u",))
CARD = DeviceID(0x148F, 0x7601, "MT7601U")

passed = failed = 0


def check(name, cond, extra=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"  PASS {name}")
    else:
        failed += 1
        print(f"  FAIL {name} {extra}")


def tree(bound="mt7601u", config="0", autoprobe="1"):
    """Stand up a real sysfs-shaped tmp tree and point the module at it."""
    d = Path(tempfile.mkdtemp(prefix="w3tree-"))
    bus = d / "usb"
    dev = bus / "1-1"
    dev.mkdir(parents=True)
    (dev / "idVendor").write_text("148f\n")
    (dev / "idProduct").write_text("7601\n")
    (dev / "bConfigurationValue").write_text(config + "\n")
    (dev / "busnum").write_text("1\n")
    (dev / "devnum").write_text("4\n")
    intf = dev / "1-1:1.0"
    intf.mkdir()
    if bound:
        drv = bus / "drivers" / bound
        drv.mkdir(parents=True)
        (intf / "driver").symlink_to(drv)
    flag = d / "autoprobe"
    flag.write_text(autoprobe + "\n")
    st.SYSFS_USB = bus
    st.AUTOPROBE = flag
    st.CONFIGURE_WAIT_S = 0.0
    return dev, flag, d


print("== bound_driver / configured ==")
dev, flag, _ = tree(bound="mt7601u", config="1")
check("bound_driver reads the driver symlink", st.bound_driver(IDS) == "mt7601u",
      st.bound_driver(IDS))
check("configured True at bConfigurationValue=1", st.configured(IDS) is True)
dev, flag, _ = tree(bound=None, config="0")
check("bound_driver empty with no symlink", st.bound_driver(IDS) == "", repr(st.bound_driver(IDS)))
check("configured False at bConfigurationValue=0", st.configured(IDS) is False)

print("== configure ==")
check("configure writes 1", st.configure(IDS) is True)
check("bConfigurationValue is now 1", (dev / "bConfigurationValue").read_text().strip() == "1")
check("configure is a no-op when already configured", st.configure(IDS) is False)

print("== autoprobe ==")
dev, flag, d = tree(autoprobe="1")
check("autoprobe reads 1", st.autoprobe() is True)
check("set_autoprobe(False)", st.set_autoprobe(False) is True)
check("flag now 0", flag.read_text().strip() == "0")
check("autoprobe reads False", st.autoprobe() is False)
check("set_autoprobe(True)", st.set_autoprobe(True) is True)
st.AUTOPROBE = d / "no-such-knob"
check("autoprobe None on a missing knob", st.autoprobe() is None)
check("set_autoprobe False on a missing knob", st.set_autoprobe(False) is False)
check("the missing knob was not created as a file", not (d / "no-such-knob").exists())

print("== requires_setup ==")
st.target_for_vidpid = lambda vid, pid: TARGET
setup = st.SetupStryker()
dev, flag, _ = tree(bound="mt7601u", config="1")
check("hot card needs setup", setup.requires_setup(CARD) is True)
dev, flag, _ = tree(bound=None, config="0")
check("unconfigured card needs setup", setup.requires_setup(CARD) is True)
dev, flag, _ = tree(bound=None, config="1")
check("cold+configured card does not", setup.requires_setup(CARD) is False)

print("== _install / uninstall ==")
dev, flag, _ = tree(bound=None, config="0", autoprobe="1")
res = asyncio.run(setup._install(TARGET))
check("_install ok", res.ok, res.message)
check("autoprobe off", flag.read_text().strip() == "0")
check("card configured", (dev / "bConfigurationValue").read_text().strip() == "1")
out = asyncio.run(setup.uninstall(CARD, None))
check("uninstall ok", out.ok, out.message)
check("autoprobe back on", flag.read_text().strip() == "1")

print("== is_stryker_guest ==")
os.environ.pop("WIFIT3_STRYKER_GUEST", None)
st.GUEST_MARKERS = ("/nope/1", "/nope/2")
check("false on a plain host", st.is_stryker_guest() is False)
marker = Path(tempfile.mkdtemp()) / "systemctl"
marker.write_text("")
st.GUEST_MARKERS = (str(marker),)
check("true with a marker present", st.is_stryker_guest() is True)
os.environ["WIFIT3_STRYKER_GUEST"] = "1"
st.GUEST_MARKERS = ()
check("true with the env override", st.is_stryker_guest() is True)

print()
print(f"PASS={passed} FAIL={failed}")
sys.exit(1 if failed else 0)
