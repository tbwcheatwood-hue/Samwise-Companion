"""Exercise a foreground launcher in its own console/process group, never by name."""

import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request


def main(release: Path, version: str) -> None:
    win = os.name == "nt"
    command = (["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                "-File", str(release / "run.ps1")] if win else
               ["bash", str(release / "run.sh")])
    opts = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if win else {"start_new_session": True}
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with tempfile.TemporaryFile() as output:
        p = subprocess.Popen(command, env={**os.environ, "SAMWISE_PORT": str(port)},
                             stdout=output, stderr=subprocess.STDOUT, **opts)
        try:
            url = f"http://127.0.0.1:{port}/api/health"
            deadline = time.monotonic() + 40
            while time.monotonic() < deadline:
                if p.poll() is not None:
                    raise AssertionError(f"launcher exited before health: {p.returncode}")
                try:
                    with client.open(url, timeout=1) as r:
                        assert json.load(r)["version"] == version
                    break
                except (urllib.error.URLError, TimeoutError):
                    time.sleep(.1)
            else:
                raise AssertionError("no response from the disposable server")
            with client.open(f"http://127.0.0.1:{port}/", timeout=5) as r:
                assert b"Samwise Companion" in r.read()
            with client.open(f"http://127.0.0.1:{port}/static/audio/test-tone.wav", timeout=5) as r:
                assert r.read(4) == b"RIFF"
            p.send_signal(signal.CTRL_BREAK_EVENT if win else signal.SIGINT)
            p.wait(timeout=20)
            # PowerShell can exit before the foreground Python finishes handling BREAK.
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                with socket.socket() as sock:
                    if sock.connect_ex(("127.0.0.1", port)) != 0:
                        break
                time.sleep(.1)
            else:
                raise AssertionError("disposable server still listening after console interrupt")
            output.seek(0)
            assert b"Application shutdown complete." in output.read(), "lifespan shutdown not observed"
            print("Health version matched, lifespan shutdown completed, loopback listener closed.")
        finally:
            if p.poll() is None:
                # Fallback cleanup only, not a passing shutdown. Target OUR child tree by PID.
                if win:
                    subprocess.run(["taskkill.exe", "/pid", str(p.pid), "/t", "/f"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
                else:
                    os.killpg(p.pid, signal.SIGKILL)
                p.wait(timeout=10)


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2])
