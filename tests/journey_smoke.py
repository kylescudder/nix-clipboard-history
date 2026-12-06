"""User journeys through the production entry points under headless Sway.

Run on Linux with:
  nix develop --command env PYTHONPATH=. python tests/journey_smoke.py --package ./result

Each popup is a separate `nix-clipboard-history show --copy-only` process driven by real
keyboard input (wtype). Each history change is checked through the CLI (`list` and
`status`) and the real Wayland clipboard (wl-paste), never through in-process state.
Copy-only mode is used because Hyprland focus and paste have no headless runtime. They
are covered by unit tests and the Sway-adapted popup regressions in wayland_smoke.py.

The copy-failure journey adds a one-shot failing `wl-copy` ahead of the real one on
PATH. The Nix wrapper puts its own wl-clipboard first on PATH, so that journey runs
the same CLI entry point from the checkout instead of the installed wrapper.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from results import ROOT, record, reset, results_dir
from sway_harness import stop, sway_session, wait_for

SUITE = "journey"
LAYER_CONFIGURED = re.compile(rb"zwlr_layer_surface_v1[@#]\d+\.configure\(")


class App:
    def __init__(self, root: Path, package: Path | None):
        self.root = root
        self.artifacts = results_dir()
        self.artifacts.mkdir(parents=True, exist_ok=True)
        self.checkout_command = [sys.executable, "-m", "nix_clipboard_history"]
        self.checkout_env = {**os.environ, "PYTHONPATH": str(ROOT)}
        if package:
            self.command = [str(package / "bin/nix-clipboard-history")]
            environment = os.environ.copy()
            environment.pop("PYTHONPATH", None)
            environment.pop("NIX_PYTHONPATH", None)
            # A checkout or development shell must not hide missing installed imports.
            self.env, self.cwd = environment, str(root)
        else:
            self.command, self.env, self.cwd = self.checkout_command, self.checkout_env, ROOT
        self.daemons = 0

    def cli(self, *args) -> subprocess.CompletedProcess:
        result = subprocess.run(
            [*self.command, *args], capture_output=True, env=self.env, cwd=self.cwd, timeout=10
        )
        assert result.returncode == 0, (args, result.stderr.decode())
        return result

    def entries(self, query: str = "") -> list[dict]:
        return json.loads(self.cli("list", query, "--limit", "1000").stdout)

    def titles(self) -> list[str]:
        return [entry["title"] for entry in self.entries()]

    def status(self) -> dict:
        return json.loads(self.cli("status").stdout)

    def start_daemon(self) -> subprocess.Popen:
        self.daemons += 1
        log = (self.artifacts / f"journey-daemon-{self.daemons}.log").open("wb")
        daemon = subprocess.Popen(
            [*self.command, "daemon"],
            stdout=log,
            stderr=subprocess.STDOUT,
            env=self.env,
            cwd=self.cwd,
        )
        daemon.log_path = Path(log.name)
        log.close()
        wait_for(lambda: self.status()["daemon_running"], "capture service")
        # Allow the watcher to bind data-control before the first selection.
        time.sleep(0.3)
        return daemon

    def popup(self, name: str, checkout: bool = False, path_prefix: str = "") -> Popup:
        env = dict(self.checkout_env if checkout else self.env)
        if path_prefix:
            env["PATH"] = path_prefix + os.pathsep + env["PATH"]
        return Popup(
            self.checkout_command if checkout else self.command,
            env,
            ROOT if checkout else self.cwd,
            self.root / f"popup-{name}.log",
        )

    def screenshot(self, name: str):
        subprocess.run(
            ["grim", str(self.artifacts / f"journey-{name}.png")],
            check=True,
            timeout=5,
        )


class Popup:
    def __init__(self, command, env, cwd, log_path: Path):
        self.log_path = log_path
        self.offset = 0
        with log_path.open("wb") as log:
            # WAYLAND_DEBUG shows when the compositor configures the layer surface, which is
            # when the popup appears. Headless Sway has no keyboard until wtype adds a
            # virtual one, and the popup then takes it because of its exclusive mode.
            self.process = subprocess.Popen(
                [*command, "show", "--copy-only"],
                stdout=log,
                stderr=subprocess.STDOUT,
                env={**env, "WAYLAND_DEBUG": "1"},
                cwd=cwd,
            )
        try:
            wait_for(self.is_mapped, "popup layer surface")
            # Let the first frame and focus grab settle before typing.
            time.sleep(0.5)
        except AssertionError as error:
            self.kill()
            trace = self.log_path.read_bytes().decode(errors="replace").splitlines()
            layer = [line for line in trace if "layer" in line][-10:]
            raise AssertionError(f"{error}. Layer protocol: {layer}. {self.output()}") from None
        except BaseException:
            self.kill()
            raise

    def is_mapped(self) -> bool:
        if self.process.poll() is not None:
            raise AssertionError(f"Popup exited with {self.process.returncode}: {self.output()}")
        with self.log_path.open("rb") as log:
            log.seek(self.offset)
            chunk = log.read()
        if LAYER_CONFIGURED.search(chunk):
            return True
        self.offset += max(0, len(chunk) - 256)
        return False

    def output(self) -> str:
        """Application messages without the protocol trace."""
        lines = self.log_path.read_bytes().decode(errors="replace").splitlines()
        return "\n".join(line for line in lines if not line.startswith("["))[-4000:]

    # Each wtype call adds a new virtual keyboard. Its leading 100 ms sleep lets GTK
    # bind it and the compositor focus the popup before the first key.
    def keys(self, *args: str, settle: float = 0.15):
        subprocess.run(["wtype", "-s", "100", *args], check=True, timeout=5)
        time.sleep(settle)

    def type(self, text: str):
        subprocess.run(["wtype", "-s", "100", "-d", "20", text], check=True, timeout=5)
        # The search is debounced by 80 ms before the list refreshes.
        time.sleep(0.4)

    def ctrl(self, key: str):
        self.keys("-M", "ctrl", "-k", key, "-m", "ctrl")

    def assert_open(self, reason: str):
        time.sleep(0.6)
        assert self.process.poll() is None, f"{reason}: popup closed. {self.output()}"

    def finish(self, reason: str):
        try:
            code = self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.kill()
            raise AssertionError(f"{reason}: popup stayed open. {self.output()}") from None
        assert code == 0, f"{reason}: popup exited with {code}. {self.output()}"

    def kill(self):
        stop(self.process, timeout=2)


def clipboard() -> bytes:
    result = subprocess.run(["wl-paste", "--no-newline"], capture_output=True, timeout=3)
    return result.stdout if result.returncode == 0 else b""


def external_copy(text: str):
    subprocess.run(
        ["wl-copy", "--type", "text/plain;charset=utf-8"],
        input=text.encode(),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=True,
        timeout=5,
    )


def children(pid: int) -> list[int]:
    found = []
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            fields = stat.read_text().rsplit(")", 1)[1].split()
        except OSError:
            continue
        if int(fields[1]) == pid:
            found.append(int(stat.parent.name))
    return found


def main(package: Path | None):
    with sway_session("clipboard-journey-") as root:
        reset(SUITE)
        app = App(root, package)
        daemon = None
        popups = []

        def popup(*args, **kwargs):
            opened = app.popup(*args, **kwargs)
            popups.append(opened)
            return opened

        def copy_and_wait(text: str):
            external_copy(text)
            wait_for(lambda: text in app.titles(), f"capture of {text!r}")

        try:
            daemon = app.start_daemon()

            # First run: no history, so Enter must neither close the popup nor copy.
            window = popup("empty")
            window.keys("-k", "Return")
            window.assert_open("Enter with no history")
            window.keys("-k", "Escape")
            window.finish("Escape with no history")
            assert clipboard() == b"" and app.status()["items"] == 0
            record(SUITE, "empty-history-copies-nothing")

            for text in ("alpha note", "beta note", "gamma note"):
                copy_and_wait(text)
            assert app.titles() == ["gamma note", "beta note", "alpha note"], app.titles()

            # Search, then copy an older item to the real clipboard.
            window = popup("search")
            window.type("alpha")
            app.screenshot("01-search")
            window.keys("-k", "Return")
            window.finish("Enter on a search result")
            assert clipboard() == b"alpha note", clipboard()
            wait_for(lambda: app.titles()[0] == "alpha note", "copied item moved to the top")
            record(SUITE, "search-copies-older-item")

            # A search without matches copies nothing and keeps the popup open.
            window = popup("no-match")
            window.type("no such clipping")
            window.keys("-k", "Return")
            window.assert_open("Enter without a match")
            window.keys("-k", "Escape")
            window.finish("Escape after a search without matches")
            assert clipboard() == b"alpha note", clipboard()
            assert len(app.entries()) == 3
            record(SUITE, "search-without-match-copies-nothing")

            # Pin gamma and delete beta from the keyboard: [alpha, gamma, beta].
            window = popup("pin-delete")
            window.keys("-k", "Down")
            window.ctrl("p")  # gamma is pinned and stays selected at the top
            window.keys("-k", "Down", "-k", "Down")
            window.ctrl("Delete")  # beta
            app.screenshot("02-pinned-and-deleted")
            window.keys("-k", "Escape")
            window.finish("Escape after pin and delete")
            entries = app.entries()
            assert [(e["title"], e["pinned"]) for e in entries] == [
                ("gamma note", True),
                ("alpha note", False),
            ], entries
            record(SUITE, "pin-and-delete-from-popup")

            # Restart capture: pin and deletion must persist, and the pin stays first
            # even though a newer copy arrives.
            daemon.send_signal(signal.SIGTERM)
            assert daemon.wait(timeout=5) == 0
            assert not app.status()["daemon_running"]
            daemon = app.start_daemon()
            copy_and_wait("delta note")
            assert app.titles() == ["gamma note", "delta note", "alpha note"], app.titles()
            assert app.entries("beta") == []
            window = popup("after-restart")
            window.keys("-k", "Return")
            window.finish("Enter after restart")
            assert clipboard() == b"gamma note", clipboard()
            record(SUITE, "history-survives-daemon-restart")

            # A copy made while the popup is open appears without reopening it.
            window = popup("live-refresh")
            copy_and_wait("epsilon note")
            time.sleep(1.2)  # the popup re-reads history every 750 ms
            # With [gamma*, epsilon, delta, alpha], Down selects epsilon. A stale list
            # would select delta instead.
            window.keys("-k", "Down", "-k", "Return")
            window.finish("Enter after a live refresh")
            assert clipboard() == b"epsilon note", clipboard()
            record(SUITE, "popup-refreshes-while-open")

            # Copy failure: the popup stays open with the clipboard unchanged, and
            # trying again succeeds.
            shim = root / "failing-wl-copy"
            shim.mkdir()
            marker = root / "fail-next-copy"
            marker.touch()
            (shim / "wl-copy").write_text(
                "#!/bin/sh\n"
                f'if [ -e "{marker}" ]; then rm -f "{marker}"; cat >/dev/null; exit 1; fi\n'
                f'exec "{shutil.which("wl-copy")}" "$@"\n'
            )
            (shim / "wl-copy").chmod(0o755)
            window = popup("copy-failure", checkout=True, path_prefix=str(shim))
            window.type("delta")
            window.keys("-k", "Return")
            window.assert_open("Failed copy")
            assert not marker.exists(), "The failing wl-copy was never called"
            assert clipboard() == b"epsilon note", clipboard()
            app.screenshot("03-copy-failed")
            window.keys("-k", "Return")
            window.finish("Retry after a failed copy")
            assert clipboard() == b"delta note", clipboard()
            record(SUITE, "copy-failure-then-retry")

            # A crashed watcher must stop the daemon with an actionable error.
            watchers = children(daemon.pid)
            assert len(watchers) == 1, watchers
            os.kill(watchers[0], signal.SIGKILL)
            assert daemon.wait(timeout=5) == 1
            assert b"Clipboard watcher exited" in daemon.log_path.read_bytes()
            assert not app.status()["daemon_running"]
            record(SUITE, "watcher-crash-stops-daemon")
            daemon = app.start_daemon()
            copy_and_wait("zeta note")
            record(SUITE, "restarted-daemon-captures-again")

            daemon.send_signal(signal.SIGTERM)
            assert daemon.wait(timeout=5) == 0
            print("Journey smoke passed.")
        finally:
            for opened in popups:
                opened.kill()
            stop(daemon)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--package", type=Path, help="Test an installed Nix package outside the checkout"
    )
    args = parser.parse_args()
    main(args.package.resolve() if args.package else None)
