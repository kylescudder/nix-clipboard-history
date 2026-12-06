"""Disposable headless Sway session shared by the Wayland runtime tests.

Everything lives in one temporary directory (HOME, XDG dirs, Wayland and IPC sockets),
so runs never touch the developer's clipboard history and need no free ports. The
compositor and helper devices are always stopped, and the directory removed, on exit.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path


def wait_for(check, description, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.05)
    raise AssertionError(f"Timed out waiting for {description}")


def stop(process, timeout=5):
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


@contextmanager
def sway_session(prefix: str):
    """Yield the session's root directory with WAYLAND_DISPLAY and SWAYSOCK exported."""
    # Sway refuses to run as root. A container can safely drop privileges for this test.
    if os.getuid() == 0:
        os.setgroups([])
        os.setgid(65534)
        os.setuid(65534)
    with tempfile.TemporaryDirectory(prefix=prefix) as directory:
        root = Path(directory)
        os.environ.update(
            {
                "HOME": directory,
                "TMPDIR": directory,
                "XDG_RUNTIME_DIR": directory,
                "XDG_DATA_HOME": str(root / "data"),
                "XDG_CONFIG_HOME": str(root / "config"),
                "WLR_BACKENDS": "headless",
                "WLR_RENDERER": "pixman",
                "WLR_HEADLESS_OUTPUTS": "2",
                "GDK_BACKEND": "wayland",
                "GSK_RENDERER": "cairo",
                "GTK_A11Y": "none",
            }
        )
        os.environ.pop("HYPRLAND_INSTANCE_SIGNATURE", None)
        os.environ.pop("WAYLAND_DISPLAY", None)
        subprocess.run(["bash", "native/build.sh", str(root / "native")], check=True)
        os.environ["NIX_CLIPBOARD_WATCHER"] = str(root / "native/nix-clipboard-history-watch")
        configuration = root / "sway.conf"
        configuration.write_text(
            "seat seat0 fallback true\nxwayland disable\n"
            "output HEADLESS-1 mode 1280x800 pos 0 0\n"
            "output HEADLESS-2 mode 1280x800 pos 1280 0\n"
            'for_window [title="Clipboard paste target"] floating enable\n'
        )
        log = (root / "sway.log").open("w+")
        compositor = subprocess.Popen(
            ["sway", "--unsupported-gpu", "--config", str(configuration)], stdout=log, stderr=log
        )
        pointer = None
        try:
            wait_for(lambda: list(root.glob("wayland-*")), "Wayland socket")
            socket = next(p for p in root.glob("wayland-*") if not p.name.endswith(".lock"))
            os.environ["WAYLAND_DISPLAY"] = socket.name
            wait_for(lambda: list(root.glob("sway-ipc*.sock")), "Sway IPC socket")
            os.environ["SWAYSOCK"] = str(next(root.glob("sway-ipc*.sock")))
            # One-shot virtual devices disappear before GTK can bind wl_pointer.
            # Keep a device connected while real wlrctl clicks drive the popup.
            protocol = os.environ["WLR_POINTER_PROTOCOL"]
            for action, filename in (
                ("client-header", "pointer-client.h"),
                ("private-code", "pointer.c"),
            ):
                subprocess.run(
                    ["wayland-scanner", action, protocol, str(root / filename)], check=True
                )
            flags = shlex.split(
                subprocess.check_output(
                    ["pkg-config", "--cflags", "--libs", "wayland-client"], text=True
                )
            )
            subprocess.run(
                [
                    "cc",
                    "tests/virtual_pointer.c",
                    str(root / "pointer.c"),
                    "-I",
                    directory,
                    *flags,
                    "-o",
                    str(root / "pointer"),
                ],
                check=True,
            )
            pointer = subprocess.Popen([str(root / "pointer"), str(root / "pointer-ready")])
            wait_for(lambda: (root / "pointer-ready").exists(), "persistent pointer")
            yield root
        except BaseException:
            log.seek(0)
            print(log.read(), file=sys.stderr)
            raise
        finally:
            stop(pointer)
            stop(compositor)
            log.close()
