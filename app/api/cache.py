"""Compiled rule sets in memory.

A background thread polls the one-row active_version table every second. When it
changes, the new version is loaded and compiled here, off the request path, and
then `current` is swapped (one reference assignment). A request reads `current`
once at the start, so it can never mix two versions. Versions are immutable, so
compiled ones are kept for replay and order repricing.
"""

import logging
import threading

from app.db import store
from app.engine import compile_ruleset
from app.engine.rules import CompiledRuleSet

log = logging.getLogger(__name__)


class RuleCache:
    def __init__(self, interval: float = 1.0):
        self.interval = interval
        self.current: CompiledRuleSet | None = None
        self._compiled: dict[int, CompiledRuleSet] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()

    def get(self, version: int) -> CompiledRuleSet | None:
        with self._lock:
            if version in self._compiled:
                return self._compiled[version]
        doc = store.load_ruleset(version)
        if doc is None:
            return None
        compiled = compile_ruleset({"version": version, **doc})
        with self._lock:
            return self._compiled.setdefault(version, compiled)

    def refresh(self) -> None:
        version = store.active_version()
        if version is not None and (self.current is None or self.current.version != version):
            self.current = self.get(version)
            log.info("now serving rule set version %s", version)

    def _poll(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                self.refresh()
            except Exception:  # keep serving the version we have; try again next tick
                log.exception("rule-set poll failed")

    def start(self) -> None:
        try:
            self.refresh()
        except Exception:
            log.exception("initial rule-set load failed")
        threading.Thread(target=self._poll, name="ruleset-poller", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
