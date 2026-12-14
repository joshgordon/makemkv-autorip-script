import asyncio
import contextlib

import drives

D = drives


class FakeDrives:
    """Scripted backend: each drive has a list of states to report in turn
    (the last one repeats)."""

    def __init__(self, script):
        self.script = {d: list(states) for d, states in script.items()}
        self.ejected = []

    def list(self):
        return sorted(self.script)

    def status(self, drive):
        states = self.script.get(drive)
        if states is None:
            return D.GONE
        return states.pop(0) if len(states) > 1 else states[0]

    async def eject(self, drive):
        self.ejected.append(drive)
        return True


def run_watcher(script, drive="/dev/sr0", rip=None, seconds=0.5):
    backend = FakeDrives(script)
    ripped = []

    async def default_rip(d):
        ripped.append(d)

    async def main():
        w = D.Watcher(drive, backend, rip or default_rip, poll_scale=0.001)
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(w.run(), seconds)

    asyncio.run(main())
    return backend, ripped


def test_rips_when_a_disc_is_ready():
    _, ripped = run_watcher({"/dev/sr0": [D.NO_DISC, D.TRAY_OPEN, D.DISC_OK, D.TRAY_OPEN]})
    assert ripped == ["/dev/sr0"]


def test_idle_states_are_logged_once_per_change_at_info(caplog):
    caplog.set_level("INFO")
    run_watcher({"/dev/sr0": [D.NO_DISC, D.NO_DISC, D.NO_DISC, D.TRAY_OPEN, D.TRAY_OPEN, D.NO_DISC]}, seconds=0.3)
    msgs = [(r.levelname, r.message) for r in caplog.records if r.message.startswith("/dev/sr0: ")]
    assert msgs == [("INFO", "/dev/sr0: empty, waiting for a disc"), ("INFO", "/dev/sr0: tray is open"),
                    ("INFO", "/dev/sr0: empty, waiting for a disc")]


def test_drive_that_will_not_report_is_ejected_without_spinning():
    backend, _ = run_watcher({"/dev/sr0": [D.NO_INFO]}, seconds=0.3)
    assert backend.ejected  # ejected...
    assert len(backend.ejected) < 200  # ...but with a delay between tries


def test_a_crashing_rip_ejects_and_keeps_watching():
    calls = []

    async def bad_rip(d):
        calls.append(d)
        raise RuntimeError("boom")

    backend, _ = run_watcher({"/dev/sr0": [D.DISC_OK, D.TRAY_OPEN, D.DISC_OK, D.TRAY_OPEN]}, rip=bad_rip)
    assert len(calls) == 2 and backend.ejected.count("/dev/sr0") == 2


def test_watcher_stops_when_the_drive_disappears():
    async def main():
        w = D.Watcher("/dev/sr9", FakeDrives({}), None, poll_scale=0.001)
        await asyncio.wait_for(w.run(), 1)  # returns instead of timing out
    asyncio.run(main())


def test_manager_picks_up_new_drives_and_runs_startup():
    backend = FakeDrives({"/dev/sr0": [D.NO_DISC]})
    started = []

    async def startup(found):
        started.append(found)

    async def main():
        m = D.DriveManager(lambda d: asyncio.sleep(0), drives=backend, poll_scale=0.001)
        task = asyncio.create_task(m.run(startup))
        await asyncio.sleep(0.1)
        backend.script["/dev/sr1"] = [D.NO_DISC]
        await asyncio.sleep(0.2)
        watching = m.watching()
        task.cancel()
        return watching

    assert asyncio.run(main()) == ["/dev/sr0", "/dev/sr1"]
    assert started == [["/dev/sr0"]]


def test_linux_backend_on_things_that_are_not_drives(tmp_path):
    b = drives.LinuxDrives()
    assert b.status(str(tmp_path / "missing")) == D.GONE
    f = tmp_path / "file"
    f.write_text("x")
    assert b.status(str(f)) == D.NO_INFO
