"""The contract between the governor and an action."""


class Action:
    """Something that is held back while media plays.

    The governor calls, on every poll:

      tick(now)      bookkeeping
      guard(now)     a reason not to engage (and to release now), or None
      engage(...)    while a qualifying session plays. Called on EVERY poll,
                     not only the first, so it must be safe to repeat.
      release(...)   once, after playback has been idle for the grace period

    `self.state` is a dictionary that the governor saves to the state store.
    Call `self.save()` to write it at once; do that BEFORE changing anything
    that could not be found again after a crash.
    """

    type = "base"
    # Release at shutdown, or leave it for the next run to adopt? Release
    # only if a missing governor would otherwise do lasting harm.
    release_on_exit = False

    def __init__(self, name, cfg, state, save):
        self.name = name
        self.cfg = cfg
        self.state = state
        self.save = save
        self.min_bitrate = float(cfg.get("min_bitrate_mbps", 0)) * 1e6
        self.engaged = bool(state.get("engaged"))

    def start(self):
        """Reconcile with the outside world once, at startup."""

    def tick(self, now):
        pass

    def guard(self, now):
        return None

    def engage(self, reason, now):
        raise NotImplementedError

    def release(self, reason, now):
        raise NotImplementedError

    def metrics(self):
        """Extra numbers for /metrics, as {name_suffix: value}."""
        return {}

    def summary(self):
        """A few words for the heartbeat log line."""
        return "engaged" if self.engaged else "idle"
