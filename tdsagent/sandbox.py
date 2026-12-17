"""Code execution sandbox.

Layers (best available is used): bubblewrap (no network, read-only FS) > `unshare -n` > plain
subprocess. Always: scrubbed environment (no secrets), private temp dir, CPU/memory/file/process
rlimits on POSIX, wall-clock kill, output cap. Run the container as non-root (see Dockerfile)."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
from dataclasses import dataclass

IS_POSIX = os.name == "posix"
SAFE_ENV_KEYS = ("PATH", "LANG", "LC_ALL", "SYSTEMROOT", "TEMP", "TMP")


@dataclass
class ExecResult:
    stdout: str
    stderr: str
    code: int
    timed_out: bool
    isolation: str

    def render(self, cap: int = 3500) -> str:
        parts = []
        if self.stdout:
            parts.append(self.stdout)
        if self.stderr:
            parts.append("[stderr]\n" + self.stderr)
        if self.timed_out:
            parts.append("[killed: time limit]")
        parts.append(f"[exit {self.code}]")
        s = "\n".join(parts)
        return s if len(s) <= cap else s[: cap // 2] + "\n...[truncated]...\n" + s[-cap // 2:]


def _limits(cpu: int, mem_mb: int):
    def apply():
        import resource
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 1))
        resource.setrlimit(resource.RLIMIT_AS, (mem_mb << 20, mem_mb << 20))
        resource.setrlimit(resource.RLIMIT_FSIZE, (20 << 20, 20 << 20))
        resource.setrlimit(resource.RLIMIT_NPROC, (128, 128))
        os.setsid()
    return apply


_REFUSED: set[str] = set()      # isolation modes this host refused once (containers without user namespaces)


def detect_isolation() -> str:
    forced = os.environ.get("SANDBOX_ISOLATION", "auto").strip().lower()
    if forced in ("bwrap", "unshare", "process"):
        return forced
    if IS_POSIX and shutil.which("bwrap") and "bwrap" not in _REFUSED:
        return "bwrap"
    if IS_POSIX and shutil.which("unshare") and "unshare" not in _REFUSED:
        return "unshare"
    return "process"


async def run_python(code: str, workdir: str | None = None, *, cpu_s: int = 20, mem_mb: int = 768,
                     wall_s: float = 40.0, out_cap: int = 20000, isolation: str | None = None,
                     network: bool = False, pass_env: dict | None = None) -> ExecResult:
    iso = "process" if network else (isolation or detect_isolation())   # network=True: no namespace isolation
    own = workdir is None
    wd = workdir or tempfile.mkdtemp(prefix="tds_")
    script = os.path.join(wd, "_run.py")
    with open(script, "w", encoding="utf-8") as f:
        f.write(code)
    env = {k: v for k, v in os.environ.items() if k in SAFE_ENV_KEYS}
    env.update(pass_env or {})        # explicit, named opt-in values only (SANDBOX_ENV_PASS)
    tmp = "/tmp" if iso == "bwrap" else wd           # the sandbox's temp dir is private: never the host's shared temp
    env.update(TMPDIR=tmp, TEMP=tmp, TMP=tmp)
    env.update(PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1", HOME=wd, MPLBACKEND="Agg",
               OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1", NUMEXPR_NUM_THREADS="1")
    # the guard runs first inside the interpreter (all isolation modes): file/network/process policy via an audit hook
    guard_src = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sandbox_guard.py")
    gcfg = {"network": bool(network), "spawn": False, "spawn_roots": [],
            "read_roots": [p for p in ("/usr", "/lib", "/lib64", "/bin", "/etc/ssl", "/etc/ld.so.cache",
                                       "/proc/self", "/proc/meminfo", "/proc/cpuinfo", "/sys/devices/system/cpu", os.environ.get("SYSTEMROOT")) if p]}
    env["TDS_GUARD"] = json.dumps(gcfg)
    if iso == "bwrap":
        guard_copy = os.path.join(wd, "_guard.py")
        shutil.copyfile(guard_src, guard_copy)
        py = [sys.executable, "-I", "/work/_guard.py", "/work/_run.py"]
    else:
        guard_copy = os.path.join(wd, "_guard.py")
        shutil.copyfile(guard_src, guard_copy)
        py = [sys.executable, "-I", guard_copy, script]
    if iso == "bwrap":
        cmd = ["bwrap", "--unshare-all", "--die-with-parent", "--ro-bind", "/usr", "/usr", "--ro-bind-try", "/lib", "/lib",
               "--ro-bind-try", "/lib64", "/lib64", "--ro-bind-try", "/bin", "/bin", "--ro-bind-try", "/etc/ssl", "/etc/ssl",
               "--ro-bind-try", os.path.dirname(os.path.dirname(sys.executable)), os.path.dirname(os.path.dirname(sys.executable)),
               "--bind", wd, "/work", "--chdir", "/work", "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", *py]
    elif iso == "unshare":
        cmd = ["unshare", "-n", "--map-root-user", *py]
    else:
        cmd = py
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, cwd=wd, env=env, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, preexec_fn=_limits(cpu_s, mem_mb) if IS_POSIX else None)
    except (FileNotFoundError, PermissionError, OSError) as e:
        if iso != "process":
            _REFUSED.add(iso)
            return await run_python(code, wd, cpu_s=cpu_s, mem_mb=mem_mb, wall_s=wall_s, out_cap=out_cap, isolation="process", network=network, pass_env=pass_env)
        return ExecResult("", f"cannot start: {e}", -1, False, iso)
    timed_out = False
    try:
        out, err = await asyncio.wait_for(proc.communicate(), wall_s)
    except asyncio.TimeoutError:
        timed_out = True
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        out, err = await proc.communicate()
    finally:
        if own:
            shutil.rmtree(wd, ignore_errors=True)
    dec = lambda b: b.decode("utf-8", "replace")[:out_cap]
    res = ExecResult(dec(out), dec(err), proc.returncode if proc.returncode is not None else -1, timed_out, iso)
    # unshare/bwrap may be present but denied (containers): retry unisolated once, flagged in result
    # only the launcher's own error lines count ("bwrap: ...", "unshare: ..."), never the user's code hitting EPERM
    if iso != "process" and res.code != 0 and any(ln.startswith((f"{iso}:", "bwrap:", "unshare:")) for ln in res.stderr.splitlines()[:5]):
        _REFUSED.add(iso)
        return await run_python(code, None if own else wd, cpu_s=cpu_s, mem_mb=mem_mb, wall_s=wall_s,
                                out_cap=out_cap, isolation="process", network=network, pass_env=pass_env)
    return res
