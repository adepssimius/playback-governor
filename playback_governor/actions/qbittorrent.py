"""Stop qBittorrent torrents while media plays."""
import http.cookiejar
import json
import urllib.error
import urllib.parse
import urllib.request

from ..util import ActionError, ConfigError, log, secret
from .base import Action

# States of a torrent that the governor must not touch: the user stopped it
# ("stopped*" in qBittorrent 5, "paused*" in 4) or it is broken.
LEAVE_ALONE = ("stoppedUP", "pausedUP", "stoppedDL", "pausedDL", "error",
               "missingFiles")


class QbittorrentAction(Action):
    """Stop torrents while media plays, start them again afterwards.

    scope: completed (default)
        Only finished torrents are stopped, so seeding stops and downloads
        keep running. A request made during a film still arrives. A download
        that finishes during playback is stopped on the next poll.
    scope: all
        Every torrent is stopped.

    Torrents that were already stopped are never touched and never started.
    The force-started state is put back after the start.

    The list of torrents the governor stopped is saved BEFORE they are
    stopped. A restart during a film then finds the list and starts them
    later. Without it they would stay stopped, with nothing to tell them
    apart from the ones the user stopped. For the same reason this action
    does not start them at shutdown: the next run adopts the list.

    Limits: a torrent that the governor stopped and the user then stops by
    hand during playback is started again at the end, and a torrent the user
    starts by hand during playback is stopped again on the next poll. The API
    gives no way to tell a user's stop from the governor's.
    """

    type = "qbittorrent"

    def __init__(self, name, cfg, state, save):
        super().__init__(name, cfg, state, save)
        if not cfg.get("url"):
            raise ConfigError("action %s: url is required" % name)
        self.url = cfg["url"].rstrip("/")
        self.scope = cfg.get("scope", "completed")
        if self.scope not in ("completed", "all"):
            raise ConfigError("action %s: scope must be completed or all" % name)
        self.timeout = float(cfg.get("timeout", 20))
        # No username means qBittorrent accepts this client without a login
        # ("Bypass authentication for clients in whitelisted IP subnets").
        self.username = cfg.get("username", "")
        self.password = secret(cfg, "password", required=bool(self.username),
                               where="action %s" % name)
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.logged_in = False
        self.verbs = None  # ("stop", "start") in v5, ("pause", "resume") in v4
        state.setdefault("stopped", [])
        state.setdefault("forced", [])

    def _call(self, path, data=None):
        body = urllib.parse.urlencode(data).encode() if data is not None else None
        req = urllib.request.Request("%s/api/v2/%s" % (self.url, path), data=body)
        try:
            with self.opener.open(req, timeout=self.timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            if e.code == 403:
                self.logged_in = False
            raise ActionError("qbittorrent %s: HTTP %d" % (path.split("?")[0], e.code))
        except (urllib.error.URLError, OSError) as e:
            raise ActionError("qbittorrent %s: %s" % (path.split("?")[0], e))

    def _ready(self):
        if self.username and not self.logged_in:
            answer = self._call("auth/login", {"username": self.username,
                                               "password": self.password})
            if b"Ok" not in answer:
                raise ActionError("qbittorrent login was refused")
            self.logged_in = True
        if self.verbs is None:
            version = self._call("app/webapiVersion").decode().strip()
            try:
                major, minor = (int(x) for x in version.split(".")[:2])
            except ValueError:
                raise ActionError("qbittorrent API version %r is not understood" % version)
            # Web API 2.11 (qBittorrent 5.0) renamed pause/resume to stop/start.
            self.verbs = ("stop", "start") if (major, minor) >= (2, 11) else ("pause", "resume")

    def _torrents(self):
        path = "torrents/info"
        if self.scope == "completed":
            path += "?filter=completed"
        try:
            return json.loads(self._call(path))
        except ValueError as e:
            raise ActionError("qbittorrent torrent list is not JSON: %s" % e)

    def engage(self, reason, now):
        self._ready()
        known = set(self.state["stopped"])
        # Everything that runs now, whether or not it is in the list already.
        # A torrent in the list can run again: an earlier stop call failed,
        # or the user started it.
        running = [t for t in self._torrents() if t.get("state") not in LEAVE_ALONE]
        new = {t["hash"] for t in running} - known
        if new or not self.engaged:
            forced = set(self.state["forced"]) | {t["hash"] for t in running
                                                  if t.get("force_start")}
            self.state["stopped"] = sorted(known | new)
            self.state["forced"] = sorted(forced)
            self.state["engaged"] = True
            self.save()  # before the stop; see the class docstring
        if running:
            self._call("torrents/" + self.verbs[0],
                       {"hashes": "|".join(sorted(t["hash"] for t in running))})
            log("%s: stopped %d torrent(s), %d in total (%s)"
                % (self.name, len(running), len(self.state["stopped"]), reason))
        elif not self.engaged:
            log("%s: on, nothing to stop (%s)" % (self.name, reason))
        self.engaged = True

    def release(self, reason, now):
        stopped, forced = self.state["stopped"], self.state["forced"]
        if stopped:
            self._ready()
            self._call("torrents/" + self.verbs[1], {"hashes": "|".join(stopped)})
            if forced:
                # A start clears the forced state, so set it again.
                self._call("torrents/setForceStart",
                           {"hashes": "|".join(forced), "value": "true"})
            log("%s: started %d torrent(s) again (%s)" % (self.name, len(stopped), reason))
        # Cleared only after the calls above worked. If qBittorrent is down,
        # the list stays and the next poll tries again.
        self.state["stopped"], self.state["forced"] = [], []
        self.engaged = self.state["engaged"] = False
        self.save()

    def metrics(self):
        return {"stopped_torrents": len(self.state["stopped"])}

    def summary(self):
        if self.engaged:
            return "%d torrent(s) stopped" % len(self.state["stopped"])
        return "torrents running"
