"""An offroad-only lease for sunnypilot's screen-off CPU power-saving policy."""
from contextlib import contextmanager
import fcntl
import json
import logging
import os
from pathlib import Path
import tempfile
import threading

from hardware import offroad

ROOT=Path(os.environ.get("COMMA_ARCHIVE_ROOT","/data/comma-archive"))/"state"
CPU=Path("/sys/devices/system/cpu")
BRIGHTNESS=Path("/sys/class/backlight/panel0-backlight/brightness")
ENGAGED=Path("/data/params/d/IsEngaged")
BOOT=Path("/proc/sys/kernel/random/boot_id")
LOG=logging.getLogger(__name__)


def dark():
    try:
        return int(BRIGHTNESS.read_text())==0
    except (OSError,ValueError):
        return False


def safe_offroad():
    try:
        return offroad() and ENGAGED.read_bytes()==b"0"
    except OSError:
        return False


def core_path(core):
    return CPU/f"cpu{core}"/"online"


def temperature_ok():
    # Avoid bringing cores online under thermal pressure; never touch thermal
    # limits, clocks, governors or the kernel's thermal cooling controls.
    readings=[]
    for path in Path("/sys/class/thermal").glob("thermal_zone*"):
        try:
            if (path/"type").read_text().strip().startswith(("cpu","gold","silv")):
                readings.append(int((path/"temp").read_text()))
        except (OSError,ValueError):
            continue
    return bool(readings) and max(readings)<75000


def save(marker,record):
    with tempfile.NamedTemporaryFile(mode="w",dir=marker.parent,delete=False) as handle:
        name=Path(handle.name)
        try:
            json.dump(record,handle)
            handle.flush()
            os.fsync(handle.fileno())
            os.replace(name,marker)
        finally:
            name.unlink(missing_ok=True)


def restore_locked(marker):
    try:
        record=json.loads(marker.read_text())
    except FileNotFoundError:
        return
    except (OSError,ValueError):
        LOG.warning("Could not read archive CPU lease.")
        return
    if record.get("boot")==BOOT.read_text().strip() and safe_offroad() and dark():
        for core in record.get("enabled",[]):
            if core in range(4,8) and safe_offroad() and dark():
                try:
                    core_path(core).write_text("0")
                except OSError:
                    LOG.warning("Could not restore CPU %s",core)
                    return
    marker.unlink(missing_ok=True)


def restore():
    ROOT.mkdir(mode=0o700,parents=True,exist_ok=True)
    with (ROOT/"cpu-lease.lock").open("a") as handle:
        fcntl.flock(handle,fcntl.LOCK_EX)
        restore_locked(ROOT/"cpu-lease.json")


@contextmanager
def performance_lease():
    ROOT.mkdir(mode=0o700,parents=True,exist_ok=True)
    marker=ROOT/"cpu-lease.json"
    with (ROOT/"cpu-lease.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        restore_locked(marker)
        record={"boot":BOOT.read_text().strip(),"enabled":[]}
        stop=threading.Event()

        def enable():
            if not safe_offroad() or not dark() or not temperature_ok():
                return
            # The known sunnypilot power-saving state is screen-off/ondemand.
            # Only respond once to that policy transition, not to subsequent
            # thermal hotplug events.
            try:
                if (CPU/"cpufreq/policy0/scaling_governor").read_text().strip()!="ondemand":
                    return
                for core in range(4,8):
                    if not safe_offroad() or not dark():
                        break
                    path=core_path(core)
                    if path.read_text().strip()=="0":
                        if core not in record["enabled"]:
                            record["enabled"].append(core)
                            save(marker,record)
                        path.write_text("1")
            except OSError:
                LOG.warning("Could not enable all requested archive CPU cores.",exc_info=True)

        def watch():
            previous=dark()
            while not stop.wait(1):
                current=dark()
                if not safe_offroad():
                    return
                if current and not previous and not stop.wait(1):
                    enable()
                previous=current

        enable()
        thread=threading.Thread(target=watch,daemon=True)
        thread.start()
        try:
            yield
        finally:
            stop.set()
            thread.join()
            restore_locked(marker)


if __name__=="__main__":
    restore()
