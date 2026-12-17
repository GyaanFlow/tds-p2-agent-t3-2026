"""Runs INSIDE the sandboxed interpreter, before agent code. Installs a CPython audit hook that:
  * only lets code READ files under allowed roots (workdir, the Python install, system libs, temp) and WRITE under workdir/temp,
  * never lets it touch secret-looking files (.env, *.session, secrets/, id_rsa ...),
  * blocks sockets unless network was granted, and even then blocks loopback/private/link-local/metadata addresses,
  * blocks shells and process spawning (except an allowlist of Python-install / browser binaries when network is granted).
An audit hook cannot be removed from Python code. It is defence in depth, NOT a VM: a determined attacker with native-code
primitives could still bypass it, which is why bwrap/containers are the real boundary (see SECURITY.md)."""
import ipaddress
import json
import os
import sys
import tempfile


def _install(cfg: dict) -> None:
    norm = lambda p: os.path.normcase(os.path.realpath(p))
    work = norm(os.getcwd())
    read_roots = {work, norm(tempfile.gettempdir()), norm(sys.prefix), norm(sys.base_prefix), norm(os.path.dirname(sys.executable)),
                  *map(norm, cfg.get("read_roots", []))}
    write_roots = {work, norm(tempfile.gettempdir())}
    spawn_roots = {norm(sys.prefix), norm(sys.base_prefix), *map(norm, cfg.get("spawn_roots", []))}
    allow_net, allow_spawn = cfg.get("network", False), cfg.get("spawn", False)
    for p in ("/dev/null", "/dev/urandom", "/dev/random", "/dev/zero", "/dev/tty"):
        read_roots.add(norm(p))
    SECRET_BITS = (".env", ".session", "secrets", "id_rsa", "id_ed25519", ".ssh", ".aws", ".netrc", ".git-credentials", "credentials", "agent.db")
    inside = lambda path, roots: any(path == r or path.startswith(r.rstrip(os.sep) + os.sep) for r in roots)
    BAD_SYMBOLS = ("open", "createfile", "creat", "system", "popen", "exec", "spawn", "fork", "socket", "connect", "syscall", "unlink",
                   "rename", "remove", "winexec", "shellexecute", "createprocess", "loadlibrary", "wsa", "mkdir", "rmdir", "ptrace", "dlopen",
                   "dup", "readlink", "symlink", "chmod", "chown", "mount", "kill", "setuid", "getenv", "environ")

    def deny(what):
        raise PermissionError(f"blocked by sandbox policy: {what}")

    def hook(event, args):
        if event == "open":
            path, mode = args[0], (args[1] or "r")
            if isinstance(path, int) or path is None:
                return
            try:
                real = norm(os.fsdecode(path))
            except Exception:
                return
            low = real.lower()
            writing = any(c in str(mode) for c in "wax+")
            if not inside(real, write_roots if writing else read_roots) and not (not writing and inside(real, read_roots)):
                deny("file access outside the working directory")
            if any(b in low.split(os.sep)[-1] or f"{os.sep}{b}{os.sep}" in low for b in SECRET_BITS) and not inside(real, {work}):
                deny("secret-looking file")
        elif event in ("os.remove", "os.rename", "os.rmdir", "os.mkdir", "shutil.rmtree", "os.chmod", "os.truncate", "os.symlink", "os.link"):
            for a in args:
                if isinstance(a, (str, bytes, os.PathLike)):
                    if not inside(norm(os.fsdecode(a)), write_roots):
                        deny("modifying files outside the working directory")
        elif event in ("os.listdir", "os.scandir"):
            a = args[0]
            if isinstance(a, (str, bytes, os.PathLike)) and not inside(norm(os.fsdecode(a)), read_roots):
                deny("listing a directory outside the working directory")
        elif event == "socket.connect" or event == "socket.sendto" or event == "socket.bind":
            addr = args[1]
            if isinstance(addr, tuple) and addr:
                if not allow_net or event == "socket.bind":
                    deny("network access is disabled")
                try:
                    ip = ipaddress.ip_address(str(addr[0]).split("%")[0])
                    if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
                        deny("connections to private/loopback/metadata addresses")
                except ValueError:
                    deny("non-IP socket address")
            elif not allow_net:
                deny("local sockets are disabled")
        elif event in ("subprocess.Popen", "os.exec", "os.posix_spawn", "os.spawn", "os.fork", "os.forkpty"):
            exe = args[0] if args else None
            if allow_spawn and event == "subprocess.Popen" and exe:
                try:
                    if inside(norm(os.fsdecode(exe)), spawn_roots):
                        return
                except Exception:
                    pass
            deny("starting other programs")
        elif event == "os.system":
            deny("shell commands")
        elif event == "ctypes.dlsym":
            name = str(args[1]).lower() if len(args) > 1 else ""
            if any(b in name for b in BAD_SYMBOLS):
                deny("native call that bypasses the sandbox")
        elif event in ("winreg.OpenKey", "winreg.CreateKey", "winreg.OpenKeyEx"):
            deny("registry access")
        elif event == "sys.settrace" or event == "sys.setprofile":
            return
        elif event in ("import",) and args and args[0] in ("pty", "ptyprocess"):
            deny("pty")

    sys.addaudithook(hook)


if __name__ == "__main__":
    cfg = json.loads(os.environ.pop("TDS_GUARD", "{}"))
    script = sys.argv[1]
    src = open(script, encoding="utf-8").read()        # read BEFORE the hook is on
    _install(cfg)
    sys.argv = [script]
    sys.path.insert(0, os.getcwd())
    exec(compile(src, script, "exec"), {"__name__": "__main__", "__file__": script})
