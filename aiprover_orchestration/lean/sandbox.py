"""Run a command under a Landlock sandbox (Linux 6.7 or later, no root) or,
on macOS, under Seatbelt (`sandbox-exec`).

    python3 -I sandbox.py [--read DIR]... [--write DIR]... [--execute PATH]...
        [--cpu-seconds N] -- command [argument]...

The command and its children may read the system directories, the Lean
toolchain (`~/.elan`) and the `--read` and `--write` trees, write only in the
`--write` trees, execute only the toolchain, the ELF loader, `git` (which Lake
runs to check package sources), and the `--execute` paths, and open no TCP
connection (Landlock
ABI 4, Linux 6.7). The environment is replaced by a minimal one, so no
credential of the caller reaches the command. The script uses the standard
library only and fails closed: without Landlock ABI 4, or on macOS without
`sandbox-exec`, it does not run the command.

Not covered by Landlock on this kernel: UDP and Unix-domain sockets, and
signals to other processes of the user; the minimal environment names no
socket, and the executable set contains no client for one (`git` has no
shell to start, and its network transports need TCP). Seatbelt applies the
same file and execution rules, denies every socket, and signals only
processes of the same sandbox; it permits Mach lookups of system services,
which the toolchain's runtime uses.
"""

import ctypes
import os
import resource
import shutil
import struct
import subprocess
import sys
from pathlib import Path

# Syscall numbers (x86_64 and aarch64 share the generic table here).
SYS_CREATE_RULESET = 444
SYS_ADD_RULE = 445
SYS_RESTRICT_SELF = 446
CREATE_RULESET_VERSION = 1
RULE_PATH_BENEATH = 1
RULE_NET_PORT = 2
PR_SET_NO_NEW_PRIVS = 38

# Filesystem rights by ABI version.
EXECUTE = 1 << 0
WRITE_FILE = 1 << 1
READ_FILE = 1 << 2
READ_DIR = 1 << 3
WRITE_TREE = sum(1 << bit for bit in range(4, 13))  # remove and make
REFER = 1 << 13  # ABI 2
TRUNCATE = 1 << 14  # ABI 3
IOCTL_DEV = 1 << 15  # ABI 5
NET_BIND_TCP = 1 << 0  # ABI 4
NET_CONNECT_TCP = 1 << 1

READ = READ_FILE | READ_DIR
SYSTEM_READ = ("/usr", "/lib", "/lib64", "/bin", "/etc")
# Shared libraries are mapped with read rights; only the ELF loader is
# executed.
SYSTEM_EXECUTE = (
    os.path.realpath("/lib64/ld-linux-x86-64.so.2"),
    os.path.realpath("/lib/ld-linux-aarch64.so.1"),
    "/usr/bin/git",
    "/usr/lib/git-core",
)
DEVICES = "/dev"
ELAN_HOME = Path(os.environ.get("ELAN_HOME") or Path.home() / ".elan")


def elf_interpreter(path: str) -> str:
    """The program interpreter (PT_INTERP) of the 64-bit ELF `path`, or ''."""
    try:
        with open(path, "rb") as elf:
            header = elf.read(64)
            if header[:5] != b"\x7fELF\x02":
                return ""
            order = "<" if header[5] == 1 else ">"
            (phoff,) = struct.unpack_from(order + "Q", header, 32)
            phentsize, phnum = struct.unpack_from(order + "HH", header, 54)
            for index in range(phnum):
                elf.seek(phoff + index * phentsize)
                kind, _, offset, _, _, size = struct.unpack(
                    order + "IIQQQQ", elf.read(40)
                )
                if kind == 3:  # PT_INTERP
                    elf.seek(offset)
                    return elf.read(size).rstrip(b"\0").decode()
    except (OSError, struct.error, UnicodeDecodeError):
        pass
    return ""


def host_git() -> tuple[str, list[str], list[str]]:
    """Where the caller's git lies when it is not the system's /usr/bin/git:
    its directory, the trees it reads and the files it executes.

    A software prefix outside /usr (the CVMFS Gentoo tree of the Alliance
    clusters) has git, its helpers, libraries and ELF loader of its own;
    without them Lake cannot read a package's remote, takes its URL for
    changed and deletes the package to clone it again."""
    if os.access("/usr/bin/git", os.X_OK):
        return "", [], []
    found = shutil.which("git")
    if not found:
        return "", [], []
    git = os.path.realpath(found)
    execute = [git]
    try:
        helpers = subprocess.run(
            [git, "--exec-path"], capture_output=True, text=True, timeout=10
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        helpers = ""
    if helpers:
        execute.append(os.path.realpath(helpers))
    read = [prefix(git)]
    interpreter = elf_interpreter(git)
    if interpreter:
        interpreter = os.path.realpath(interpreter)
        execute.append(interpreter)
        # The prefix holding the loader holds the libraries it maps.
        read.append(prefix(interpreter))
    return os.path.dirname(found), sorted(set(read)), execute


def prefix(path: str) -> str:
    """The software prefix of `path` in `<prefix>/[usr/]{bin,lib,...}/file`:
    its libraries, configuration (etc/) and loader cache lie beneath it."""
    parent = os.path.dirname(os.path.dirname(path))
    return os.path.dirname(parent) if os.path.basename(parent) == "usr" else parent
# Module trees of the caller (a package library), passed on and readable.
LEAN_PATH = os.environ.get("LEAN_PATH", "")

# macOS: the system trees (the dyld cache lies under /System), and the git
# of the developer tools, which /usr/bin/git starts through xcrun.
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
DARWIN_READ = (
    "/System",
    "/usr",
    "/bin",
    "/private/etc",
    "/private/var/db/dyld",
    "/private/var/db/xcode_select_link",
    "/private/var/select",
    "/Library/Developer/CommandLineTools",
    "/Applications/Xcode.app",
)
DARWIN_EXECUTE = (
    "/usr/bin/git",
    "/usr/bin/xcrun",
    "/Library/Developer/CommandLineTools/usr",
    "/Applications/Xcode.app/Contents/Developer",
)


class RulesetAttr(ctypes.Structure):
    _fields_ = [
        ("handled_access_fs", ctypes.c_uint64),
        ("handled_access_net", ctypes.c_uint64),
    ]


class PathBeneathAttr(ctypes.Structure):
    _pack_ = 1
    _fields_ = [
        ("allowed_access", ctypes.c_uint64),
        ("parent_fd", ctypes.c_int32),
    ]


class NetPortAttr(ctypes.Structure):
    _pack_ = 1
    _fields_ = [
        ("allowed_access", ctypes.c_uint64),
        ("port", ctypes.c_uint64),
    ]


libc = ctypes.CDLL(None, use_errno=True)
libc.syscall.restype = ctypes.c_long


def abi_version() -> int:
    """Landlock ABI of the running kernel; 0 when unavailable."""
    version = libc.syscall(
        SYS_CREATE_RULESET, None, ctypes.c_size_t(0), CREATE_RULESET_VERSION
    )
    return max(int(version), 0)


def restrict(
    read: list[str],
    write: list[str],
    execute: list[str],
    abi: int,
    connect_ports: tuple[int, ...] = (),
) -> None:
    """Confine this process and its future children to the given trees and
    to TCP connections to `connect_ports`."""
    handled = EXECUTE | WRITE_FILE | READ | WRITE_TREE
    handled |= REFER if abi >= 2 else 0
    handled |= TRUNCATE if abi >= 3 else 0
    handled |= IOCTL_DEV if abi >= 5 else 0
    attr = RulesetAttr(handled, NET_BIND_TCP | NET_CONNECT_TCP)
    size = ctypes.sizeof(RulesetAttr) if abi >= 4 else 8
    ruleset = libc.syscall(
        SYS_CREATE_RULESET, ctypes.byref(attr), ctypes.c_size_t(size), 0
    )
    if ruleset < 0:
        raise OSError(ctypes.get_errno(), "landlock_create_ruleset")
    writable = handled & ~EXECUTE
    rights = [(path, READ) for path in read]
    rights += [(path, READ | EXECUTE) for path in execute]
    rights += [(path, writable) for path in write]
    rights += [(DEVICES, READ | WRITE_FILE | (IOCTL_DEV if abi >= 5 else 0))]
    for path, access in rights:
        if not os.path.exists(path):
            continue
        fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
        # A rule on a file may carry only file rights.
        if not os.path.isdir(path):
            access &= EXECUTE | WRITE_FILE | READ_FILE | TRUNCATE
        rule = PathBeneathAttr(access & handled, fd)
        status = libc.syscall(
            SYS_ADD_RULE, ruleset, RULE_PATH_BENEATH, ctypes.byref(rule), 0
        )
        os.close(fd)
        if status < 0:
            raise OSError(ctypes.get_errno(), f"landlock_add_rule {path}")
    for port in connect_ports:
        rule = NetPortAttr(NET_CONNECT_TCP, port)
        status = libc.syscall(
            SYS_ADD_RULE, ruleset, RULE_NET_PORT, ctypes.byref(rule), 0
        )
        if status < 0:
            raise OSError(ctypes.get_errno(), f"landlock_add_rule {port}")
    if libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "prctl(NO_NEW_PRIVS)")
    if libc.syscall(SYS_RESTRICT_SELF, ruleset, 0) < 0:
        raise OSError(ctypes.get_errno(), "landlock_restrict_self")
    os.close(ruleset)


def restrict_network(connect_ports: tuple[int, ...], abi: int) -> None:
    """Confine this process and its future children to TCP connections to
    `connect_ports`; files are left as they are."""
    attr = RulesetAttr(0, NET_BIND_TCP | NET_CONNECT_TCP)
    ruleset = libc.syscall(
        SYS_CREATE_RULESET,
        ctypes.byref(attr),
        ctypes.c_size_t(ctypes.sizeof(RulesetAttr)),
        0,
    )
    if ruleset < 0:
        raise OSError(ctypes.get_errno(), "landlock_create_ruleset")
    for port in connect_ports:
        rule = NetPortAttr(NET_CONNECT_TCP, port)
        status = libc.syscall(
            SYS_ADD_RULE, ruleset, RULE_NET_PORT, ctypes.byref(rule), 0
        )
        if status < 0:
            raise OSError(ctypes.get_errno(), f"landlock_add_rule {port}")
    if libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "prctl(NO_NEW_PRIVS)")
    if libc.syscall(SYS_RESTRICT_SELF, ruleset, 0) < 0:
        raise OSError(ctypes.get_errno(), "landlock_restrict_self")
    os.close(ruleset)


def seatbelt_arguments(
    read: list[str], write: list[str], execute: list[str]
) -> list[str]:
    """`sandbox-exec` arguments that confine the command to the given trees
    under a deny-by-default profile; the trees are passed as parameters, so
    no path is quoted into the profile."""
    parameters = []
    rules = {}
    grants = (
        ("file-read*", [*read, *execute, *write]),
        ("file-write*", write),
        ("process-exec", execute),
    )
    for operation, paths in grants:
        for path in filter(os.path.exists, paths):
            name = f"P{len(parameters) // 2}"
            parameters += ["-D", f"{name}={path}"]
            kind = "subpath" if os.path.isdir(path) else "literal"
            rules.setdefault(operation, []).append(f'({kind} (param "{name}"))')
    profile = [
        "(version 1)",
        "(deny default)",
        # Apple's base profile of system processes: what dyld and libSystem
        # read and look up at startup, without user files or the network.
        '(import "bsd.sb")',
        "(allow process-fork sysctl-read mach-lookup ipc-posix-shm"
        " file-read-metadata)",
        "(allow process-info* (target self))",
        "(allow signal (target same-sandbox))",
        f'(allow file-read* file-write* file-ioctl (subpath "{DEVICES}"))',
        *(f"(allow {op} {' '.join(paths)})" for op, paths in rules.items()),
    ]
    return [SANDBOX_EXEC, "-p", "\n".join(profile), *parameters]


def minimal_environment(home: str, git_dir: str = "") -> dict[str, str]:
    """The environment of the command: tool paths and nothing else."""
    # Lake reads the remote of each package with git, which refuses a
    # repository of another owner: the shared packages of a per-user server.
    # Exactly the project's packages are admitted as safe directories.
    packages = sorted(
        os.path.realpath(path)
        for path in (Path(home) / ".lake" / "packages").glob("*/")
    )
    trusted = {
        f"GIT_CONFIG_{field}_{index}": value
        for index, package in enumerate(packages)
        for field, value in (("KEY", "safe.directory"), ("VALUE", package))
    }
    return {
        "PATH": f"{ELAN_HOME / 'bin'}:/usr/bin:/bin" + (f":{git_dir}" if git_dir else ""),
        "ELAN_HOME": str(ELAN_HOME),
        "HOME": home,
        "TMPDIR": home,
        "LANG": "C.UTF-8",
        **({"LEAN_PATH": LEAN_PATH} if LEAN_PATH else {}),
        "GIT_CONFIG_COUNT": str(len(packages)),
        **trusted,
    }


def main(arguments: list[str]) -> None:
    if "--" not in arguments:
        sys.exit("usage: sandbox.py [--read DIR] [--write DIR] -- command")
    split = arguments.index("--")
    options, command = arguments[:split], arguments[split + 1 :]
    read, write, execute, cpu_seconds, memory_mb = [], [], [], 0, 0
    for flag, value in zip(options[::2], options[1::2]):
        if flag == "--read":
            read.append(os.path.realpath(value))
        elif flag == "--write":
            write.append(os.path.realpath(value))
        elif flag == "--execute":
            execute.append(os.path.realpath(value))
        elif flag == "--cpu-seconds":
            cpu_seconds = int(value)
        elif flag == "--memory-mb":
            memory_mb = int(value)
        else:
            sys.exit(f"sandbox.py: unknown option {flag}")
    if not command or not write:
        sys.exit("sandbox.py: a command and a --write tree are required")
    # A binary outside the system (a Nix build) has an ELF loader of its own,
    # which the kernel executes with it, and a Nix build links its libraries
    # from other store paths; the store holds only public build outputs.
    execute += [loader for loader in map(elf_interpreter, execute) if loader]
    if any(path.startswith("/nix/store/") for path in execute):
        read.append("/nix/store")
    # A command that is this script's own Python may be a wrapper (a Nix
    # environment) that executes the interpreter running here.
    if os.path.realpath(sys.executable) in execute and os.path.exists("/proc/self/exe"):
        execute.append(os.path.realpath("/proc/self/exe"))
    if cpu_seconds:
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
    if memory_mb:
        resource.setrlimit(resource.RLIMIT_AS, (memory_mb << 20, memory_mb << 20))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    elan_home = os.path.realpath(ELAN_HOME)
    git_dir = ""
    if sys.platform == "darwin":
        if not os.access(SANDBOX_EXEC, os.X_OK):
            sys.exit(f"sandbox.py: {SANDBOX_EXEC} not found; refusing to run")
        command = [
            *seatbelt_arguments(
                read=[*DARWIN_READ, *read, *filter(None, LEAN_PATH.split(":"))],
                write=write,
                execute=[*DARWIN_EXECUTE, elan_home, *execute],
            ),
            *command,
        ]
    else:
        abi = abi_version()
        if abi < 4:
            sys.exit(f"sandbox.py: Landlock ABI {abi} < 4; refusing to run")
        git_dir, git_read, git_execute = host_git()
        restrict(
            read=[*SYSTEM_READ, *git_read, *read, *filter(None, LEAN_PATH.split(":"))],
            write=write,
            execute=[*SYSTEM_EXECUTE, *git_execute, elan_home, *execute],
            abi=abi,
        )
    os.execvpe(command[0], command, minimal_environment(write[0], git_dir))


if __name__ == "__main__":
    main(sys.argv[1:])
