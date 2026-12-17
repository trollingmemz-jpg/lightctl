"""
Polls CUPS for print job state changes and fires 'cups.job_completed' /
'cups.job_error' events.

Uses polling (not the CUPS D-Bus notifier) because it needs zero extra
CUPS-side configuration - just a working `cups` (pycups) install. If you'd
rather use CUPS's native D-Bus signals for lower latency, cupsd can be told
to publish org.cups.cupsd.Notifier events via a subscription with
recipient_uri="dbus://"; that's a reasonable follow-up if 1-2s polling
latency ever bugs you.

CUPS job-state values: 3=pending, 4=held, 5=processing, 6=stopped,
7=canceled, 8=aborted, 9=completed.
"""

import time

import cups

_ERROR_STATES = {6, 7, 8}
_COMPLETED_STATE = 9


class CupsMonitor:
    def __init__(self, callback, poll_interval=2, printers=None):
        self.callback = callback
        self.poll_interval = poll_interval
        self.printers = set(printers) if printers else None
        self.conn = cups.Connection()
        self._known_states = {}

    def poll_once(self):
        not_completed = self.conn.getJobs(which_jobs="not-completed", my_jobs=False)
        completed = self.conn.getJobs(which_jobs="completed", my_jobs=False, limit=20)
        all_jobs = {**not_completed, **completed}

        for job_id, job in all_jobs.items():
            printer_uri = job.get("printer-uri", "")
            if self.printers and not any(p in printer_uri for p in self.printers):
                continue

            state = job.get("job-state")
            prev_state = self._known_states.get(job_id)
            if state == prev_state:
                continue
            self._known_states[job_id] = state
            self._dispatch(job_id, job, state)

        # Keep the seen-state dict from growing forever
        if len(self._known_states) > 500:
            self._known_states.clear()

    def _dispatch(self, job_id, job, state):
        event = None
        if state == _COMPLETED_STATE:
            event = "cups.job_completed"
        elif state in _ERROR_STATES:
            event = "cups.job_error"

        if event:
            self.callback(
                event,
                {
                    "job_id": job_id,
                    "printer": job.get("printer-uri", ""),
                    "title": job.get("job-name", ""),
                    "state": state,
                },
            )

    def run(self):
        print("[cups_monitor] watching print jobs")
        while True:
            try:
                self.poll_once()
            except Exception as e:
                print(f"[cups_monitor] error: {e}")
            time.sleep(self.poll_interval)
