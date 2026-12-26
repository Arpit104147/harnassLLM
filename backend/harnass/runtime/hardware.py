"""Which graphics chips this computer has, and what they can run."""

from __future__ import annotations

import ctypes.util
import os
import platform as _platform
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from pydantic import BaseModel


Vendor = Literal["nvidia", "amd", "intel", "apple"]
_VENDORS: dict[str, Vendor] = {"0x10de": "nvidia", "0x1002": "amd", "0x8086": "intel"}
_PLAIN_NAMES: dict[Vendor, str] = {
    "nvidia": "NVIDIA graphics",
    "amd": "AMD graphics",
    "intel": "Intel graphics",
    "apple": "Apple Silicon graphics",
}
_COMPANIES: dict[Vendor, str] = {
    "nvidia": "NVIDIA",
    "amd": "AMD",
    "intel": "Intel",
    "apple": "Apple",
}
_CUDA_RE = re.compile(r"CUDA(?: UMD)? Version:\s*(\d+\.\d+)")
_SMI_TIMEOUT_S = 5.0


class Chip(BaseModel):
    """One graphics chip."""

    vendor: Vendor
    name: str


class Hardware(BaseModel):
    """What llama.cpp can use on this computer."""

    machine: str  # as in the names of the official builds: x64 or arm64
    chips: list[Chip] = []
    cuda: str = ""  # the newest CUDA the NVIDIA driver can run, empty without one
    vulkan: bool = False
    rocm: bool = False
    metal: bool = False

    def has(self, vendor: Vendor) -> bool:
        """Return whether there is a graphics chip of this company."""
        return any(chip.vendor == vendor for chip in self.chips)

    def summary(self) -> str:
        """Say in one line what was found."""
        if not self.chips:
            return "No graphics chip found"
        works = [
            name
            for name, there in (
                ("Metal", self.metal),
                (f"CUDA {self.cuda}", bool(self.cuda)),
                ("ROCm", self.rocm),
                ("Vulkan", self.vulkan),
            )
            if there
        ]
        names = " and ".join(chip.name for chip in self.chips)
        return f"{names}, works with {' and '.join(works)}" if works else f"{names}, not ready to be used"


def machine_name() -> str:
    """Return the processor type as the official builds call it."""
    raw = _platform.machine().lower()
    return {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64"}.get(raw, raw)


def _nvidia_smi(*arguments: str) -> str:
    """Ask NVIDIA's own program. A missing or failing one gives nothing."""
    try:
        done = subprocess.run(
            ["nvidia-smi", *arguments],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=_SMI_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout if done.returncode == 0 else ""


def _listed_name(root: Path, vendor: str, device: str) -> str:
    """Look a chip up in the system's list of PCI devices."""
    for path in (root / "usr/share/misc/pci.ids", root / "usr/share/hwdata/pci.ids"):
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        inside = False
        for line in lines:
            if line.startswith(vendor[2:]):
                inside = True
            elif inside and line.startswith(f"\t{device[2:]} "):
                # `GA107M [GeForce RTX 3050 Mobile]`: the name in brackets is the known one
                name = line.split(maxsplit=1)[1].strip()
                known = re.search(r"\[(.+)\]", name)
                return known[1] if known else name
            elif inside and line and line[0] not in "\t#":
                break
    return ""


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="ascii").strip().lower()
    except (OSError, UnicodeError):
        return ""


def _sysctl(key: str) -> str:
    """Read a macOS sysctl key, or return empty text if unavailable."""
    try:
        done = subprocess.run(
            ["sysctl", "-n", key],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=_SMI_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def _windows_gpus() -> list[str]:
    """List Windows display adapter names via PowerShell CIM query."""
    try:
        done = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name",
            ],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=_SMI_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if done.returncode != 0:
        return []
    return [line.strip() for line in done.stdout.splitlines() if line.strip()]


def _vendor_of_name(name: str) -> Vendor | None:
    lower = name.lower()
    if any(tok in lower for tok in ("nvidia", "geforce", "quadro", "rtx", "gtx")):
        return "nvidia"
    if any(tok in lower for tok in ("amd", "radeon")):
        return "amd"
    if "intel" in lower:
        return "intel"
    return None


def detect(
    root: Path = Path("/"),
    *,
    smi: Callable[..., str] = _nvidia_smi,
    find_library: Callable[[str], str | None] = ctypes.util.find_library,
    platform: str | None = None,
    machine: str | None = None,
    sysctl: Callable[[str], str] = _sysctl,
    win_gpus: Callable[[], list[str]] = _windows_gpus,
) -> Hardware:
    """Look for graphics chips and their drivers. `root` lets a test bring its own computer."""
    active_platform = sys.platform if platform is None else platform
    active_machine = machine_name() if machine is None else machine
    if active_platform == "darwin":
        if active_machine == "arm64":
            name = sysctl("machdep.cpu.brand_string").strip() or _PLAIN_NAMES["apple"]
            if not name.startswith("Apple"):
                name = f"Apple {name}"
            return Hardware(machine=active_machine, chips=[Chip(vendor="apple", name=name)], metal=True)
        return Hardware(machine=active_machine, chips=[], metal=False)

    if active_platform == "win32":
        names = win_gpus()
        nvidia_names = [
            n.strip() for n in smi("--query-gpu=name", "--format=csv,noheader").splitlines() if n.strip()
        ]
        cuda_match = _CUDA_RE.search(smi())
        cuda = cuda_match[1] if cuda_match else ""
        if not names and nvidia_names:
            names = list(nvidia_names)
        chips: list[Chip] = []
        for raw_name in names:
            vendor = _vendor_of_name(raw_name)
            if vendor is None:
                continue
            label = raw_name if raw_name.startswith(_COMPANIES[vendor]) else f"{_COMPANIES[vendor]} {raw_name}"
            chips.append(Chip(vendor=vendor, name=label))
        sys_root = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
        vulkan_ok = bool(find_library("vulkan-1")) or (sys_root / "vulkan-1.dll").is_file()
        hardware = Hardware(machine=active_machine, chips=chips, cuda=cuda)
        hardware.vulkan = bool(chips) and vulkan_ok
        hardware.rocm = hardware.has("amd") and bool(find_library("amdhip64"))
        return hardware

    cards = sorted(
        (p for p in (root / "sys/class/drm").glob("card*") if re.fullmatch(r"card\d+", p.name)),
        key=lambda p: int(p.name[4:]),
    )
    found = [(_read(c / "device/vendor"), _read(c / "device/device")) for c in cards]
    found = [(vendor, device) for vendor, device in found if vendor in _VENDORS]
    nvidia_names: list[str] = []
    cuda = ""
    if any(_VENDORS[vendor] == "nvidia" for vendor, _ in found):
        nvidia_names = [n.strip() for n in smi("--query-gpu=name", "--format=csv,noheader").splitlines() if n.strip()]
        match = _CUDA_RE.search(smi())
        cuda = match[1] if match else ""
    chips = []
    for vendor_id, device in found:
        vendor = _VENDORS[vendor_id]
        name = nvidia_names.pop(0) if vendor == "nvidia" and nvidia_names else _listed_name(root, vendor_id, device)
        if not name:
            name = _PLAIN_NAMES[vendor]
        elif not name.startswith(_COMPANIES[vendor]):
            name = f"{_COMPANIES[vendor]} {name}"
        chips.append(Chip(vendor=vendor, name=name))
    drivers = [root / "usr/share/vulkan/icd.d", root / "etc/vulkan/icd.d"]
    hardware = Hardware(machine=active_machine, chips=chips, cuda=cuda)
    hardware.vulkan = bool(find_library("vulkan")) and any(any(d.glob("*.json")) for d in drivers)
    hardware.rocm = hardware.has("amd") and (root / "dev/kfd").exists()
    return hardware
