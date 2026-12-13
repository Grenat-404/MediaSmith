"""Exec a production media binary with no network syscalls and a file size ceiling."""

import ctypes
import errno
import os
import shutil
import signal
import sys

if __package__:
    from .engine_fs import confine
else:
    from engine_fs import confine


class SyscallArgument(ctypes.Structure):
    _fields_ = [("index", ctypes.c_uint), ("operation", ctypes.c_int),
                ("datum_a", ctypes.c_uint64), ("datum_b", ctypes.c_uint64)]


def bind_parent(parent):
    if sys.platform != "linux":
        return
    system = ctypes.CDLL(None, use_errno=True)
    if system.prctl(1, signal.SIGKILL, 0, 0, 0) != 0:  # PR_SET_PDEATHSIG
        raise OSError(ctypes.get_errno(), "Impossible de lier le processus à son superviseur.")
    if parent <= 1 or os.getppid() != parent:
        raise SystemExit("Le superviseur du traitement s’est arrêté.")


def run(executable, arguments, maximum, parent, *, workspace=None, code=None, deno_cache=False):
    import resource

    bind_parent(parent)
    command = shutil.which(executable)
    if command is None:
        raise FileNotFoundError("Le moteur configuré est introuvable.")
    command = os.path.realpath(command)
    library = ctypes.CDLL("libseccomp.so.2")
    library.seccomp_init.argtypes = [ctypes.c_uint32]
    library.seccomp_init.restype = ctypes.c_void_p
    library.seccomp_rule_add.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint]
    library.seccomp_rule_add_array.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int,
                                               ctypes.c_uint, ctypes.POINTER(SyscallArgument)]
    library.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    library.seccomp_load.argtypes = [ctypes.c_void_p]
    library.seccomp_release.argtypes = [ctypes.c_void_p]
    context = library.seccomp_init(0x7FFF0000)  # SCMP_ACT_ALLOW
    if not context:
        raise RuntimeError("Impossible d’initialiser le filtre de processus.")
    try:
        deny = 0x00050000 | errno.EPERM  # SCMP_ACT_ERRNO
        for name in (b"socket", b"socketcall", b"connect", b"bind", b"listen", b"accept", b"accept4", b"io_uring_setup",
                     b"ptrace", b"process_vm_readv", b"process_vm_writev", b"pidfd_getfd", b"pidfd_send_signal",
                     b"kill", b"tkill", b"rt_sigqueueinfo", b"rt_tgsigqueueinfo", b"setsid", b"setpgid",
                     b"setns", b"unshare", b"bpf", b"chmod", b"fchmodat", b"fchmodat2", b"chown", b"lchown",
                     b"fchownat", b"utime", b"utimes", b"futimesat", b"utimensat", b"setxattr", b"lsetxattr",
                     b"setxattrat", b"removexattr", b"lremovexattr", b"removexattrat"):
            number = library.seccomp_syscall_resolve_name(name)
            if number >= 0 and library.seccomp_rule_add(context, deny, number, 0) != 0:
                raise RuntimeError("Impossible d’installer le filtre d’appels système du moteur.")
        different = 1  # SCMP_CMP_NE
        for name, argument in ((b"tgkill", SyscallArgument(0, different, os.getpid(), 0)),
                               (b"prlimit64", SyscallArgument(0, different, 0, 0))):
            number = library.seccomp_syscall_resolve_name(name)
            if number >= 0 and library.seccomp_rule_add_array(context, deny, number, 1, ctypes.byref(argument)) != 0:
                raise RuntimeError("Impossible d’isoler le moteur des autres processus.")
        if library.seccomp_load(context) != 0:
            raise RuntimeError("Impossible d’activer le filtre réseau du moteur.")
    finally:
        library.seccomp_release(context)
    resource.setrlimit(resource.RLIMIT_FSIZE, (maximum, maximum))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    environment = {name: os.environ[name] for name in ("LANG", "LC_ALL", "LC_CTYPE", "TZ") if name in os.environ}
    environment["PATH"] = "/usr/local/bin:/usr/bin"
    environment["HOME"] = environment["TMPDIR"] = str(workspace or "/nonexistent")
    if deno_cache:
        environment["DENO_DIR"] = str(workspace)
    confine(command, workspace, code)
    os.execve(command, [command, *arguments], environment)


if __name__ == "__main__":
    run(sys.argv[5], sys.argv[6:], int(sys.argv[1]), int(sys.argv[2]),
        workspace=sys.argv[3] or None, code=sys.argv[4] or None)
