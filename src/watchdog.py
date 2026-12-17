"""
Fail-fast supervision for the OCR pipeline.

vLLM 0.9.1 only reports engine death when the engine core process shuts down
*gracefully*: it pushes an ENGINE_CORE_DEAD sentinel over the output socket on
its way out, and the client raises EngineDeadError when it sees that frame.
When the cgroup OOM killer SIGKILLs the engine core (or a tensor-parallel
worker), the sentinel is never sent, so the client's output thread sits in
zmq.Poller.poll() forever and generate() never returns. There is no timeout on
that path. Job 1343767 hung that way and burned two days of its 48h walltime
before SLURM cancelled it.

This module supervises the run from the outside and takes the whole process
group down instead of hanging:

  * liveness -- the vLLM child processes captured at startup must stay alive
  * progress -- the pipeline must report a heartbeat every so often

Either check failing kills the job with a non-zero exit status, so SLURM
records it as FAILED and the walltime is released immediately.
"""

import faulthandler
import os
import signal
import sys
import threading
import time

import psutil

# Exit status used when the watchdog aborts the run. Distinct from ordinary
# Python failures (1) so it is recognisable in SLURM accounting.
WATCHDOG_EXIT_CODE = 86

_ACTIVE: "PipelineWatchdog | None" = None


def heartbeat(note: str | None = None) -> None:
    """Report progress to the active watchdog. No-op when none is running."""
    watchdog = _ACTIVE
    if watchdog is not None:
        watchdog.beat(note)


class PipelineWatchdog:
    def __init__(self, stall_timeout_s: float, poll_interval_s: float = 30.0):
        self.stall_timeout_s = stall_timeout_s
        self.poll_interval_s = poll_interval_s
        self._lock = threading.Lock()
        self._last_beat = time.monotonic()
        self._last_beat_note = "startup"
        self._watched: tuple[psutil.Process, ...] = ()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # -- progress ---------------------------------------------------------
    def beat(self, note: str | None = None) -> None:
        with self._lock:
            self._last_beat = time.monotonic()
            if note:
                self._last_beat_note = note

    def _stalled_for(self) -> tuple[float, str]:
        with self._lock:
            return time.monotonic() - self._last_beat, self._last_beat_note

    # -- liveness ---------------------------------------------------------
    def watch_current_children(self) -> list[int]:
        """
        Snapshot the vLLM process tree. Call this once the engine is up: only
        the processes captured here are monitored, so transient helpers spawned
        later (and expected to exit) can never trigger a false abort.
        """
        try:
            watched = tuple(psutil.Process().children(recursive=True))
        except psutil.Error as e:  # pragma: no cover - diagnostics only
            print(f"[watchdog] could not inspect child processes: {e}")
            watched = ()
        self._watched = watched
        return [p.pid for p in watched]

    def _dead_children(self) -> list[psutil.Process]:
        dead = []
        for proc in self._watched:
            try:
                # is_running() re-checks the creation time, so a recycled PID
                # is correctly reported as dead rather than as this process.
                if not proc.is_running() or proc.status() == psutil.STATUS_ZOMBIE:
                    dead.append(proc)
            except psutil.NoSuchProcess:
                dead.append(proc)
            except psutil.Error:
                continue
        return dead

    # -- lifecycle --------------------------------------------------------
    def start(self) -> "PipelineWatchdog":
        global _ACTIVE
        _ACTIVE = self
        self.beat("watchdog started")
        self._thread = threading.Thread(
            target=self._run, name="PipelineWatchdog", daemon=True
        )
        self._thread.start()
        print(
            f"[watchdog] active: abort if no progress for {self.stall_timeout_s:.0f}s "
            f"or if a vLLM child process dies."
        )
        return self

    def stop(self) -> None:
        global _ACTIVE
        self._stop.set()
        if _ACTIVE is self:
            _ACTIVE = None

    def __enter__(self) -> "PipelineWatchdog":
        return self.start()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()

    def _run(self) -> None:
        while not self._stop.wait(self.poll_interval_s):
            dead = self._dead_children()
            if dead:
                pids = ", ".join(str(p.pid) for p in dead)
                self._abort(
                    f"vLLM child process(es) [{pids}] died unexpectedly. "
                    f"The engine cannot recover and generate() would block "
                    f"forever; check for an OOM kill in the job's SLURM log."
                )

            stalled_for, note = self._stalled_for()
            if stalled_for > self.stall_timeout_s:
                self._abort(
                    f"no progress for {stalled_for:.0f}s "
                    f"(limit {self.stall_timeout_s:.0f}s); "
                    f"last checkpoint: {note}."
                )

    def _abort(self, reason: str) -> None:
        print("\n" + "=" * 71, file=sys.stderr)
        print(f"[watchdog] ABORTING RUN: {reason}", file=sys.stderr)
        print("=" * 71, file=sys.stderr)
        print("[watchdog] stack trace of all threads at abort:", file=sys.stderr)
        sys.stderr.flush()
        faulthandler.dump_traceback(file=sys.stderr, all_threads=True)

        for stream in (sys.stdout, sys.stderr):
            try:
                stream.flush()
            except ValueError:
                pass

        self._kill_children()

        # os._exit skips interpreter shutdown on purpose: normal teardown runs
        # vLLM's atexit handlers, which join the very engine processes that are
        # already wedged, and would hang exactly as we are trying to avoid.
        os._exit(WATCHDOG_EXIT_CODE)

    def _kill_children(self) -> None:
        """SIGKILL anything still alive so no GPU-holding orphans survive."""
        try:
            survivors = psutil.Process().children(recursive=True)
        except psutil.Error:
            return

        for proc in survivors:
            try:
                proc.send_signal(signal.SIGKILL)
            except psutil.Error:
                continue

        psutil.wait_procs(survivors, timeout=10)
