"""Keep BTN2 available to reload roki-head even when it is stopped."""

from contextlib import closing
import subprocess
import sys


def reload_head():
    try:
        subprocess.Popen(["espeak", "-ven-m1", "-a50", "Process re-load"])
    except OSError as exc:
        print(f"Process reload announcement failed: {exc}", file=sys.stderr)

    # Always attempt start, including when the service was already stopped.
    for action in ("stop", "start"):
        try:
            subprocess.run(["dinitctl", action, "roki-head"], check=True)
        except (OSError, subprocess.CalledProcessError) as exc:
            print(f"roki-head {action} failed: {exc}", file=sys.stderr)


def listen(device, ecodes):
    held = ecodes.KEY_F14 in device.active_keys()
    dropped = False
    for event in device.read_loop():
        if event.type == ecodes.EV_SYN and event.code == ecodes.SYN_DROPPED:
            dropped = True
        elif dropped:
            if event.type == ecodes.EV_SYN and event.code == ecodes.SYN_REPORT:
                held = ecodes.KEY_F14 in device.active_keys()
                dropped = False
        elif event.type == ecodes.EV_KEY and event.code == ecodes.KEY_F14:
            if event.value == 0:
                held = False
            elif event.value == 1 and not held:
                held = True
                reload_head()


def main():
    from evdev import InputDevice, ecodes, list_devices

    for path in list_devices():
        with closing(InputDevice(path)) as device:
            if device.name == "roki-head-buttons":
                listen(device, ecodes)
                return
    raise SystemExit("roki-head-buttons unavailable")


if __name__ == "__main__":
    main()
