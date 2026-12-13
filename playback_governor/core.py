"""The loop: ask the media servers what plays, then drive each action."""
import time

from .actions import make_action
from .sources import make_source
from .util import ActionError, log

PREFIX = "playback_governor_"


class Governor:
    def __init__(self, cfg, store, metrics, clock=time.time,
                 sources=None, actions=None):
        self.cfg = cfg
        self.store = store
        self.metrics = metrics
        self.clock = clock
        self.grace = float(cfg["release_grace"])
        self.heartbeat = float(cfg["heartbeat_interval"])
        self.states = store.load()
        if not isinstance(self.states, dict):
            self.states = {}
        self.sources = sources if sources is not None else [
            make_source(c) for c in cfg["sources"]]
        if actions is not None:
            self.actions = actions
        else:
            self.actions = [
                make_action(c, self.states.setdefault(c["name"], {}), self.save)
                for c in cfg["actions"]]
        self.last_active = {a.name: None for a in self.actions}
        self.last_heartbeat = None

    def save(self):
        self.store.save(self.states)

    def start(self):
        for action in self.actions:
            action.start()
            if action.engaged:
                log("%s: still engaged from a previous run" % action.name)

    def tick(self):
        now = self.clock()
        sessions, up = [], {}
        for source in self.sources:
            found, ok = source.poll()
            sessions += found
            up[source.name] = ok

        m = self.metrics
        for name in ("sessions", "stream_bitrate_bits"):
            m.drop(PREFIX + name)
        for source in self.sources:
            mine = [s for s in sessions if s.source == source.name]
            m.set(PREFIX + "source_up", int(up[source.name]), {"source": source.name})
            m.set(PREFIX + "stream_bitrate_bits", round(sum(s.bitrate for s in mine)),
                  {"source": source.name})
            for method in sorted({s.method for s in mine}):
                m.set(PREFIX + "sessions",
                      sum(1 for s in mine if s.method == method),
                      {"source": source.name, "play_method": method})
            if not up[source.name]:
                m.bump(PREFIX + "source_errors_total", {"source": source.name})

        for action in self.actions:
            labels = {"action": action.name}
            qualifying = [s for s in sessions if s.bitrate >= action.min_bitrate]
            if qualifying:
                self.last_active[action.name] = now
            blocked = None
            try:
                action.tick(now)
                blocked = action.guard(now)
                if blocked:
                    if action.engaged:
                        action.release("guard: %s" % blocked, now)
                elif qualifying:
                    # On every poll, not only the first. See Action.engage.
                    action.engage("%d of %d session(s) qualify"
                                  % (len(qualifying), len(sessions)), now)
                elif action.engaged:
                    last = self.last_active[action.name]
                    # None: engaged from a previous run, and nothing has
                    # played since this one started. Release at once.
                    if last is None or now - last > self.grace:
                        action.release("idle %ds" % self.grace, now)
            except ActionError as e:
                log("WARN %s: %s" % (action.name, e))
                m.bump(PREFIX + "action_errors_total", labels)
            m.set(PREFIX + "action_engaged", int(action.engaged), labels)
            m.set(PREFIX + "action_qualifying_sessions", len(qualifying), labels)
            m.set(PREFIX + "action_guard_tripped", int(bool(blocked)), labels)
            for key, value in action.metrics().items():
                m.set("%s%s_%s" % (PREFIX, action.type.replace("-", "_"), key),
                      value, labels)

        if self.last_heartbeat is None or now - self.last_heartbeat >= self.heartbeat:
            # Without this line the log is silent between changes, and
            # silence looks the same as a hang.
            self.last_heartbeat = now
            log("%d session(s) | %s | %s" % (
                len(sessions),
                ", ".join("%s=%s" % (n, "up" if ok else "DOWN")
                          for n, ok in sorted(up.items())),
                " | ".join("%s: %s" % (a.name, a.summary()) for a in self.actions)))

    def shutdown(self):
        now = self.clock()
        for action in self.actions:
            if action.engaged and action.release_on_exit:
                try:
                    action.release("shutting down", now)
                except ActionError as e:
                    log("WARN %s: could not release at exit: %s" % (action.name, e))
            elif action.engaged:
                log("%s: left engaged; the next run takes over" % action.name)
        try:
            self.save()
        except ActionError as e:
            log("WARN could not save the state at exit: %s" % e)
