"""Restrict a Linux engine to its runtime and the current job's workspace."""

import ctypes
import os
import platform
import stat
from pathlib import Path

EXEC = 1 << 0
WRITE = 1 << 1
READ = 1 << 2
LIST = 1 << 3
REMOVE_DIR = 1 << 4
REMOVE_FILE = 1 << 5
MAKE_DIR = 1 << 7
MAKE_FILE = 1 << 8
TRUNCATE = 1 << 14
HANDLED = (1 << 15) - 1
WORK = READ | LIST | WRITE | TRUNCATE | REMOVE_DIR | REMOVE_FILE | MAKE_DIR | MAKE_FILE


class Ruleset(ctypes.Structure):
    _fields_ = [("handled_access_fs", ctypes.c_uint64)]


class PathRule(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]


def checked(result, operation):
    if result < 0:
        raise OSError(ctypes.get_errno(), operation)
    return result


def confine(executable, workspace=None, code=None):
    if platform.machine() not in ("x86_64", "aarch64"):
        raise RuntimeError("Le confinement Landlock exige Linux amd64 ou arm64.")
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    create, add_rule, restrict_self = 444, 445, 446
    abi = checked(libc.syscall(create, None, 0, 1), "Landlock est indisponible sur ce système.")
    if abi < 3:
        raise RuntimeError("Le confinement des moteurs exige Landlock ABI 3 ou supérieur.")
    ruleset = Ruleset(HANDLED)
    fd = checked(libc.syscall(create, ctypes.byref(ruleset), ctypes.sizeof(ruleset), 0), "Création du confinement")

    def allow(path, rights):
        try:
            target = os.open(path, os.O_PATH | os.O_CLOEXEC)
        except FileNotFoundError:
            return
        try:
            if not stat.S_ISDIR(os.fstat(target).st_mode):
                rights &= ~(LIST | REMOVE_DIR | REMOVE_FILE | MAKE_DIR | MAKE_FILE)
            rule = PathRule(rights, target)
            checked(libc.syscall(add_rule, fd, 1, ctypes.byref(rule), 0), "Configuration d’un chemin de confiance")
        finally:
            os.close(target)

    try:
        for directory in ("/lib", "/lib64", "/usr/lib", "/usr/local/lib", "/usr/share/fonts",
                          "/usr/share/fontconfig", "/usr/share/zoneinfo", "/etc/fonts"):
            allow(directory, READ | LIST)
        for file in ("/etc/ld.so.cache", "/etc/localtime", "/dev/urandom", "/dev/random"):
            allow(file, READ)
        for loader in ("/lib64/ld-linux-x86-64.so.2", "/lib/ld-linux-aarch64.so.1"):
            allow(loader, READ | EXEC)
        allow("/dev/null", READ | WRITE)
        allow(executable, EXEC | READ)
        if code:
            package = Path(code)
            allow(package, READ | LIST)
        if workspace:
            allow(workspace, WORK)
        checked(libc.prctl(38, 1, 0, 0, 0), "Désactivation des nouveaux privilèges")
        checked(libc.syscall(restrict_self, fd, 0), "Activation du confinement Landlock")
    finally:
        os.close(fd)
