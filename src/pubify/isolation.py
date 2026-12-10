"""Run an engine in a separate process with a minimal, offline environment (review v0.2 R-07/R-12).

This is environment-level isolation, not a sandbox: the child gets an allow-listed
environment, offline switches for model hubs, proxies pointing at a closed local
port, no API keys, a wall-clock timeout and peak-memory accounting. A firewall
rule would be needed to *guarantee* no network access (decided against, U-NETWORK).
"""
from __future__ import annotations

import os
import re
import subprocess
import time
from dataclasses import asdict, dataclass
from pathlib import Path

import psutil

_ENV_ALLOW = (
    "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "USERPROFILE", "HOMEDRIVE", "HOMEPATH",
    "LOCALAPPDATA", "APPDATA", "PROGRAMDATA", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "OS", "HOME",
)
DEAD_PROXY = "http://127.0.0.1:9"
OFFLINE_ENV = {
    "HF_HUB_OFFLINE": "1",
    "TRANSFORMERS_OFFLINE": "1",
    "HF_DATASETS_OFFLINE": "1",
    "HF_HUB_DISABLE_TELEMETRY": "1",
    "DO_NOT_TRACK": "1",
    "HTTP_PROXY": DEAD_PROXY,
    "HTTPS_PROXY": DEAD_PROXY,
    "ALL_PROXY": DEAD_PROXY,
    "http_proxy": DEAD_PROXY,
    "https_proxy": DEAD_PROXY,
    "NO_PROXY": "",
    "PYTHONNOUSERSITE": "1",
    "PYTHONIOENCODING": "utf-8",
    "PYTHONUTF8": "1",
}
_NETWORK_HINT = re.compile(
    r"ProxyError|ConnectionError|Max retries exceeded|127\.0\.0\.1:9|getaddrinfo|Name or service not known"
    r"|Could not connect|LocalEntryNotFoundError|offline mode is enabled|OfflineModeIsEnabled"
    r"|URLError|WinError 10061|Connection refused|NewConnectionError|ConnectTimeout",
    re.IGNORECASE,
)


@dataclass
class RunResult:
    returncode: int | None
    elapsed_seconds: float
    timed_out: bool
    peak_rss_mb: float
    network_suspected: bool
    stdout_tail: str
    stderr_tail: str

    def to_dict(self) -> dict:
        return asdict(self)


def build_env(path_dirs: list[Path | str], extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: os.environ[k] for k in _ENV_ALLOW if k in os.environ}
    system = Path(os.environ.get("SYSTEMROOT", r"C:\Windows"))
    env["PATH"] = os.pathsep.join([str(p) for p in path_dirs] + [str(system / "System32"), str(system)])
    env.update(OFFLINE_ENV)
    env.update(extra or {})
    for key in list(env):
        if key.endswith("_API_KEY") or key in ("OPENAI_API_KEY", "MISTRAL_API_KEY", "ANTHROPIC_API_KEY", "HF_TOKEN"):
            del env[key]
    return env


def _kill_tree(proc: subprocess.Popen, ps: psutil.Process) -> None:
    try:
        for child in ps.children(recursive=True):
            child.kill()
    except psutil.Error:
        pass
    proc.kill()


def run(cmd: list[str], cwd: Path, env: dict[str, str], timeout: float, poll: float = 0.2, log_dir: Path | None = None) -> RunResult:
    """Run ``cmd`` in ``cwd``; stdout/stderr go to ``log_dir`` (default: ``cwd``)."""
    cwd.mkdir(parents=True, exist_ok=True)
    log_dir = log_dir or cwd
    log_dir.mkdir(parents=True, exist_ok=True)
    out_path, err_path = log_dir / "_stdout.txt", log_dir / "_stderr.txt"
    start = time.monotonic()
    peak = 0.0
    timed_out = False
    with out_path.open("wb") as out, err_path.open("wb") as err:
        proc = subprocess.Popen(cmd, cwd=str(cwd), env=env, stdout=out, stderr=err, stdin=subprocess.DEVNULL)
        ps = psutil.Process(proc.pid)
        try:
            while proc.poll() is None:
                try:
                    rss = ps.memory_info().rss + sum(c.memory_info().rss for c in ps.children(recursive=True))
                    peak = max(peak, rss)
                except psutil.Error:
                    pass
                if time.monotonic() - start > timeout:
                    timed_out = True
                    _kill_tree(proc, ps)
                    break
                time.sleep(poll)
        except BaseException:  # Ctrl+C stops a batch: the engine must not outlive it (FR-021)
            _kill_tree(proc, ps)
            proc.wait()
            raise
        proc.wait()
    elapsed = time.monotonic() - start
    stdout = out_path.read_text(encoding="utf-8", errors="replace")
    stderr = err_path.read_text(encoding="utf-8", errors="replace")
    return RunResult(
        returncode=None if timed_out else proc.returncode,
        elapsed_seconds=round(elapsed, 2),
        timed_out=timed_out,
        peak_rss_mb=round(peak / 1048576, 1),
        network_suspected=bool(_NETWORK_HINT.search(stderr) or _NETWORK_HINT.search(stdout)),
        stdout_tail=stdout[-2000:],
        stderr_tail=stderr[-4000:],
    )
