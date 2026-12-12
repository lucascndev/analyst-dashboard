"""One background refresh per Streamlit process, shared by browser sessions."""
from contextlib import closing
from threading import Lock, Thread

from .data import connect, refresh


class RefreshJob:
    def __init__(self):
        self.lock = Lock()
        self.running = False
        self.progress = (0, 0, "Loading exchange listings")
        self.results = {}
        self.generation = 0

    def snapshot(self):
        with self.lock:
            return self.running, self.progress, self.results, self.generation

    def start(self, limit=None, force=False):
        with self.lock:
            if self.running:
                return False
            self.running = True
            self.progress = (0, 0, "Loading exchange listings")
            self.results = {}
        Thread(target=self._run, args=(limit, force), daemon=True, name="market-refresh").start()
        return True

    def _progress(self, done, total, ticker):
        with self.lock:
            self.progress = (done, total, ticker)

    def _run(self, limit, force):
        try:
            with closing(connect()) as connection:
                results = refresh(connection, progress=self._progress, limit=limit, force=force)
        except Exception as exc:
            results = {"Provider": f"Refresh failed: {exc}"}
        with self.lock:
            self.results = results
            self.running = False
            self.generation += 1


job = RefreshJob()
