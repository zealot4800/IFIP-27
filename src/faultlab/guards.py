"""What keeps an unattended recording of many hours safe.

  busy            other work on the machine would spoil the timing of a recording
  lab_slot        a broadcast storm runs alone, other incidents side by side
  only_instance   one queue per lab, and none after repeated crashes
"""
import contextlib
import fcntl
import json
import os
import socket
import subprocess
import time

STORMS = {"l2_loop"}  # fault types that could disturb the other labs on the machine
MAX_UNCLEAN, UNCLEAN_HOURS = 2, 12

# Exit codes of the queue. The systemd unit starts it again after a crash, but not after these.
SETUP, UNHEALTHY, CRASHES, FAILURES = 2, 3, 4, 5


class Refused(Exception):
    """The queue must not start or go on. A person has to look at it first."""

    def __init__(self, code, why):
        super().__init__(why)
        self.code = code


def write_json(path, value):
    """Never leaves half a file behind."""
    with open(path + ".tmp", "w") as f:
        json.dump(value, f, indent=1, default=str)
        f.flush()
        os.fsync(f.fileno())
    os.replace(path + ".tmp", path)


# ---------------------------------------------------------------- a busy machine
def online_cpus():
    """CPUs this process may use. One that was taken offline does not count."""
    return len(os.sched_getaffinity(0))


def gpu_used_mb():
    """None without an NVIDIA GPU."""
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=15, check=True).stdout
        return sum(map(float, out.split()))
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def busy(max_gpu_mb, max_load):
    """Why a recording should wait, or None. A limit of 0 is no limit."""
    used = gpu_used_mb() if max_gpu_mb else None
    if used is not None and used > max_gpu_mb:
        return f"GPU busy ({used:.0f} MB used > {max_gpu_mb:.0f} MB)"
    load = os.getloadavg()[0]
    return f"load {load:.1f} > {max_load:.1f}" if max_load and load > max_load else None


# ---------------------------------------------------------------- locks
@contextlib.contextmanager
def lab_slot(folder, alone):
    """Hold a slot for one incident: "shared", or "exclusive" when it has to run alone. Everyone
    passes the turnstile first and a storm waits in it, or else a steady stream of ordinary
    incidents from the other labs could keep it waiting forever."""
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "turnstile.lock"), "a") as turnstile, \
            open(os.path.join(folder, "exclusive.lock"), "a") as slot:
        fcntl.flock(turnstile, fcntl.LOCK_EX)
        fcntl.flock(slot, fcntl.LOCK_EX if alone else fcntl.LOCK_SH)
        fcntl.flock(turnstile, fcntl.LOCK_UN)
        yield "exclusive" if alone else "shared"  # closing the files gives the locks back


@contextlib.contextmanager
def only_instance(root, log, forgive=False):
    """Hold the queue of one lab. The .running file is removed at a clean stop. If it is still there
    at the next start, the last run crashed, and two crashes within hours point to a problem with
    the machine. `forgive` starts anyway."""
    marker, history = os.path.join(root, ".running"), os.path.join(root, "unclean.jsonl")
    with open(os.path.join(root, ".queue.lock"), "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused(SETUP, "another queue is already running for this topology") from None
        if forgive and os.path.exists(history):
            os.rename(history, f"{history}.cleared-{int(time.time())}")
        if os.path.exists(marker):
            _note_unclean_stop(marker, history, log)
        recent = [t for t in _unclean_stops(history) if time.time() - t < UNCLEAN_HOURS * 3600]
        if len(recent) >= MAX_UNCLEAN:
            raise Refused(CRASHES, f"{len(recent)} unclean stops in {UNCLEAN_HOURS} h; refusing to start. Check the "
                                   "machine, then run once with --clear-crash-guard")
        write_json(marker, {"pid": os.getpid(), "boot_id": _boot_id(), "start": time.time(),
                            "host": socket.gethostname()})
        try:
            yield
        finally:
            with contextlib.suppress(OSError):
                os.remove(marker)


def is_running(root):
    """True while a queue holds the lab, whatever marker files an earlier one left."""
    try:
        with open(os.path.join(root, ".queue.lock")) as lock:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except FileNotFoundError:
        return False
    except BlockingIOError:
        return True
    return False


def _note_unclean_stop(marker, history, log):
    try:
        with open(marker) as f:
            old = json.load(f)
    except ValueError:
        old = {}
    why = "reboot" if old.get("boot_id") != _boot_id() else "process ended"
    with open(history, "a") as f:
        f.write(json.dumps({"t": time.time(), "why": why, "old": old}) + "\n")
    os.remove(marker)  # counted once, even if this start is refused
    log(f"previous run did not stop cleanly ({why})")


def _unclean_stops(history):
    if not os.path.exists(history):
        return []
    with open(history) as f:
        return [json.loads(line)["t"] for line in f]


def _boot_id():
    with open("/proc/sys/kernel/random/boot_id") as f:
        return f.read().strip()
