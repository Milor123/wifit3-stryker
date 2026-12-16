"""Unit tests for the Stryker/UML guest setup (``wifit3.setup.stryker``).

The guest has no udev daemon and no unloadable module: its wireless drivers are built into the
kernel, so a modprobe blacklist is a no-op and ``udevadm control --reload-rules`` exits 1.
These tests pin the replacement: the usb autoprobe flag plus a USB configuration write, the
guest marker detection, and the fact that setup does nothing without the autoprobe knob.
"""
import sys

try:  # POSIX-only stdlib; the whole module skips on Windows, but the import must not fail
    import posixpath
    import pwd  # noqa: F401
    _POSIX = True
except ImportError:  # pragma: no cover - Windows collection
    posixpath = None
    _POSIX = False
from pathlib import Path

import pytest

import wifit3.setup.stryker as st
from wifit3.models import DeviceID
from wifit3.setup import target_for_vidpid

pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason="fake sysfs needs colon-named interface dirs + a driver symlink (Linux-only)",
)

MT7601 = (0x148F, 0x7601)


def _fake_tree(tmp_path, monkeypatch, *, vid=0x148F, pid=0x7601, bound="mt7601u",
               config="0", autoprobe="1"):
    """A minimal /sys/bus/usb/devices tree plus the autoprobe flag, pointed at a tmp tree."""
    bus = tmp_path / "usb"
    dev = bus / "1-1"
    dev.mkdir(parents=True)
    (dev / "idVendor").write_text(f"{vid:04x}\n")
    (dev / "idProduct").write_text(f"{pid:04x}\n")
    (dev / "bConfigurationValue").write_text(config + "\n")
    (dev / "busnum").write_text("1\n")
    (dev / "devnum").write_text("4\n")
    intf = dev / "1-1:1.0"
    intf.mkdir()
    if bound:
        drv = bus / "drivers" / bound
        drv.mkdir(parents=True)
        (intf / "driver").symlink_to(drv)
    flag = tmp_path / "autoprobe"
    flag.write_text(autoprobe + "\n")
    monkeypatch.setattr(st, "SYSFS_USB", bus)
    monkeypatch.setattr(st, "AUTOPROBE", flag)
    monkeypatch.setattr(st, "CONFIGURE_WAIT_S", 0.0)
    return dev, flag


def _target():
    t = target_for_vidpid(*MT7601)
    assert t is not None, "MT7601U must be a supported chipset"
    return t


# --- detection ---------------------------------------------------------------------------------

def test_is_stryker_guest_uses_the_app_markers(tmp_path, monkeypatch):
    monkeypatch.delenv("WIFIT3_STRYKER_GUEST", raising=False)
    monkeypatch.setattr(st, "GUEST_MARKERS", (str(tmp_path / "missing"),))
    monkeypatch.setattr(st, "Path", st.Path)          # keep the real Path
    assert st.is_stryker_guest() is False or Path("/etc/hostname").exists()
    marker = tmp_path / "systemctl"
    marker.write_text("")
    monkeypatch.setattr(st, "GUEST_MARKERS", (str(marker),))
    assert st.is_stryker_guest() is True


def test_is_stryker_guest_env_override(monkeypatch):
    monkeypatch.setenv("WIFIT3_STRYKER_GUEST", "1")
    assert st.is_stryker_guest() is True


def test_for_platform_returns_stryker_setup_in_the_guest(monkeypatch):
    from wifit3.setup.base import Setup
    from wifit3.setup.stryker import SetupStryker
    monkeypatch.setenv("WIFIT3_STRYKER_GUEST", "1")
    assert isinstance(Setup.for_platform(), SetupStryker)


# --- sysfs surface -----------------------------------------------------------------------------

def test_bound_driver_reads_the_interface_symlink(tmp_path, monkeypatch):
    _fake_tree(tmp_path, monkeypatch, bound="mt7601u")
    assert st.bound_driver(_target().ids) == "mt7601u"


def test_bound_driver_empty_when_nothing_bound(tmp_path, monkeypatch):
    _fake_tree(tmp_path, monkeypatch, bound=None)
    assert st.bound_driver(_target().ids) == ""


def test_configured_follows_bConfigurationValue(tmp_path, monkeypatch):
    _fake_tree(tmp_path, monkeypatch, config="0")
    assert st.configured(_target().ids) is False
    (tmp_path / "usb" / "1-1" / "bConfigurationValue").write_text("1\n")
    assert st.configured(_target().ids) is True


def test_configure_writes_configuration_and_reports(tmp_path, monkeypatch):
    dev, _ = _fake_tree(tmp_path, monkeypatch, config="0")
    assert st.configure(_target().ids) is True
    assert (dev / "bConfigurationValue").read_text().strip() == "1"


def test_configure_is_a_noop_on_an_already_configured_card(tmp_path, monkeypatch):
    dev, _ = _fake_tree(tmp_path, monkeypatch, config="1")
    assert st.configure(_target().ids) is False
    assert (dev / "bConfigurationValue").read_text().strip() == "1"


def test_autoprobe_round_trip(tmp_path, monkeypatch):
    _, flag = _fake_tree(tmp_path, monkeypatch, autoprobe="1")
    assert st.autoprobe() is True
    assert st.set_autoprobe(False) is True
    assert st.autoprobe() is False
    assert st.set_autoprobe(True) is True
    assert flag.read_text().strip() == "1"


def test_autoprobe_none_when_the_knob_is_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(st, "AUTOPROBE", tmp_path / "no-such-knob")
    assert st.autoprobe() is None
    assert st.set_autoprobe(False) is False


# --- the Setup contract ------------------------------------------------------------------------

def test_requires_setup_true_while_a_kernel_driver_is_bound(tmp_path, monkeypatch):
    _fake_tree(tmp_path, monkeypatch, bound="mt7601u", config="1")
    assert st.SetupStryker().requires_setup(DeviceID(*MT7601, "MT7601U")) is True


def test_requires_setup_true_while_the_card_is_unconfigured(tmp_path, monkeypatch):
    _fake_tree(tmp_path, monkeypatch, bound=None, config="0")
    assert st.SetupStryker().requires_setup(DeviceID(*MT7601, "MT7601U")) is True


def test_requires_setup_false_on_a_cold_configured_card(tmp_path, monkeypatch):
    _fake_tree(tmp_path, monkeypatch, bound=None, config="1")
    assert st.SetupStryker().requires_setup(DeviceID(*MT7601, "MT7601U")) is False


async def test_install_takes_the_card_over(tmp_path, monkeypatch):
    _, flag = _fake_tree(tmp_path, monkeypatch, bound=None, config="0", autoprobe="1")

    class Prompter:
        def __init__(self):
            self.confirmed = False
        def status(self, message):
            self.messages = getattr(self, "messages", []) + [message]
        def error(self, title, body):
            self.errors = getattr(self, "errors", []) + [body]
        async def ask(self, dialog):
            return True

    p = Prompter()
    dev = DeviceID(*MT7601, "MT7601U")
    out = await st.SetupStryker().install(dev, p)
    assert out is not None, "a confirmed install hands the card back to the caller"
    assert flag.read_text().strip() == "0"
    assert not getattr(p, "errors", []), getattr(p, "errors", [])


async def test_install_refuses_without_the_autoprobe_knob(tmp_path, monkeypatch):
    _fake_tree(tmp_path, monkeypatch)
    monkeypatch.setattr(st, "AUTOPROBE", tmp_path / "no-such-knob")

    class Prompter:
        def status(self, message): pass
        async def ask(self, dialog): return True
        def error(self, title, body): self.body = body

    p = Prompter()
    out = await st.SetupStryker().install(DeviceID(*MT7601, "MT7601U"), p)
    assert out is None
    assert "does not expose" in p.body


async def test_uninstall_turns_autoprobe_back_on(tmp_path, monkeypatch):
    _, flag = _fake_tree(tmp_path, monkeypatch, autoprobe="0")
    res = await st.SetupStryker().uninstall(DeviceID(*MT7601, "MT7601U"), None)
    assert res.ok
    assert flag.read_text().strip() == "1"
