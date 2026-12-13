"""Pause Ceph scrubs while media plays, within safety limits."""
import json
from datetime import datetime, timezone

from ..ceph import ceph
from ..util import ActionError, log
from .base import Action

FLAGS = ("noscrub", "nodeep-scrub")


def utc_day():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


class CephScrubAction(Action):
    """Set noscrub and nodeep-scrub while media plays.

    Scrubs compete with client reads on spinning disks hard enough to stall
    a high-bitrate stream. But a scrub that never runs trades a problem you
    can see (a freeze) for one you cannot (bit rot nobody detected). So the
    pause is refused, and an active pause is lifted, when a guard trips:

      * any PG's last deep scrub is older than max_deep_scrub_age_days
      * more than max_backlog_fraction of PGs are past osd_deep_scrub_interval
      * today's total pause time is over daily_cap_seconds

    If the backlog cannot be read, the guard counts as tripped.

    This action releases at shutdown. A governor that is gone must not leave
    scrubs off. Flags that someone else set are never cleared.
    """

    type = "ceph-scrub"
    release_on_exit = True

    def __init__(self, name, cfg, state, save, runner=ceph):
        super().__init__(name, cfg, state, save)
        self.ceph = runner
        # Set this above the current worst case, not below it. Otherwise the
        # guard is tripped all the time and the action never engages.
        self.max_age = float(cfg.get("max_deep_scrub_age_days", 45))
        self.max_backlog = float(cfg.get("max_backlog_fraction", 0.25))
        self.daily_cap = float(cfg.get("daily_cap_seconds", 21600))
        self.check_interval = float(cfg.get("pg_check_interval", 300))
        state.setdefault("day", utc_day())
        state.setdefault("suppressed_today", 0.0)
        self.engaged = False  # decided in start(), from the cluster itself
        self.since = None
        self.last_check = None
        self.last_save = 0.0
        self.oldest = 0.0
        self.backlog = 0.0

    def _flags(self):
        try:
            dump = json.loads(self.ceph("osd", "dump", "-f", "json", timeout=30))
        except ValueError as e:
            raise ActionError("ceph osd dump is not JSON: %s" % e)
        current = set(dump.get("flags_set") or [])
        if not current:  # older releases have only the string form
            current = set(str(dump.get("flags", "")).split(","))
        return {f for f in FLAGS if f in current}

    def start(self):
        try:
            current = self._flags()
        except ActionError as e:
            log("WARN %s: cannot read the osd flags: %s" % (self.name, e))
            return
        if current and self.state.get("engaged"):
            log("%s: adopting flags set by a previous run: %s"
                % (self.name, ", ".join(sorted(current))))
            self.engaged = True
        elif current:
            log("%s: flags %s were set by someone else; leaving them alone"
                % (self.name, ", ".join(sorted(current))))
        self.state["engaged"] = self.engaged

    def tick(self, now):
        if self.state["day"] != utc_day():
            log("%s: new UTC day, the pause budget starts again (was %.0fs)"
                % (self.name, self.state["suppressed_today"]))
            self.state["day"], self.state["suppressed_today"] = utc_day(), 0.0
            self.save()
        if self.engaged and self.since is not None:
            self.state["suppressed_today"] += now - self.since
        self.since = now if self.engaged else None
        if self.engaged and now - self.last_save >= 60:
            self.last_save = now
            self.save()

    def _interval_days(self):
        try:
            seconds = float(self.ceph("config", "get", "osd",
                                      "osd_deep_scrub_interval").strip())
            return seconds / 86400.0
        except (ActionError, ValueError):
            return 7.0  # Ceph's own default

    def _backlog(self):
        """(oldest deep scrub age in days, fraction of PGs past the interval)"""
        try:
            pgs = json.loads(self.ceph("pg", "dump", "pgs", "-f", "json", timeout=120))
        except ValueError as e:
            raise ActionError("ceph pg dump is not JSON: %s" % e)
        if isinstance(pgs, dict):  # some releases wrap the list
            pgs = pgs.get("pg_stats") or pgs.get("pg_ready") or []
        interval = self._interval_days()
        current = datetime.now(timezone.utc)
        oldest, past, total = 0.0, 0, 0
        for pg in pgs:
            stamp = pg.get("last_deep_scrub_stamp")
            if not stamp:
                continue
            try:
                when = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%S.%f%z")
            except ValueError:
                continue
            age = (current - when).total_seconds() / 86400.0
            total += 1
            oldest = max(oldest, age)
            if age > interval:
                past += 1
        return oldest, (past / total if total else 0.0)

    def guard(self, now):
        if self.last_check is None or now - self.last_check >= self.check_interval:
            try:
                self.oldest, self.backlog = self._backlog()
                self.last_check = now
            except ActionError as e:
                log("WARN %s: the deep scrub backlog check failed: %s" % (self.name, e))
                self.oldest, self.backlog = float("inf"), 1.0  # fail safe
        if self.oldest > self.max_age:
            return "oldest deep scrub is %.1f days" % self.oldest
        if self.backlog > self.max_backlog:
            return "%.0f%% of PGs are past the deep scrub interval" % (self.backlog * 100)
        if self.state["suppressed_today"] >= self.daily_cap:
            return "the daily cap of %ds is used" % self.daily_cap
        return None

    def engage(self, reason, now):
        if self.engaged:
            return
        # Saved first: if this process dies between the two steps, the next
        # run finds the flags, knows they are its own, and clears them later.
        self.state["engaged"] = True
        self.save()
        for flag in FLAGS:
            self.ceph("osd", "set", flag)
        self.engaged = True  # only now: a failed set is tried again
        self.since = now
        log("%s: paused scrubs (%s)" % (self.name, reason))

    def release(self, reason, now):
        for flag in FLAGS:
            self.ceph("osd", "unset", flag)
        self.engaged = self.state["engaged"] = False
        self.since = None
        self.save()
        log("%s: resumed scrubs (%s), %.0fs paused today"
            % (self.name, reason, self.state["suppressed_today"]))

    def metrics(self):
        return {
            "suppressed_seconds_today": round(self.state["suppressed_today"]),
            "oldest_deep_scrub_age_days":
                round(self.oldest, 2) if self.oldest != float("inf") else -1,
            "deep_scrub_backlog_fraction": round(self.backlog, 4),
        }

    def summary(self):
        return "%s, backlog %.0f%%, oldest %.1fd, %.0fs/%.0fs of today's budget" % (
            "scrubs PAUSED" if self.engaged else "scrubs running",
            self.backlog * 100, self.oldest, self.state["suppressed_today"],
            self.daily_cap)
