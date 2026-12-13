"""Pause the SABnzbd download queue while media plays."""
import json
import urllib.error
import urllib.parse
import urllib.request

from ..util import ActionError, ConfigError, log, secret
from .base import Action


class SabnzbdAction(Action):
    """Pause the whole queue while media plays, resume it afterwards.

    If the queue was already paused when playback started, the governor
    leaves it alone and does not resume it at the end. Whether the pause is
    the governor's is saved before the pause, so a restart during playback
    still resumes the queue later.
    """

    type = "sabnzbd"

    def __init__(self, name, cfg, state, save):
        super().__init__(name, cfg, state, save)
        if not cfg.get("url"):
            raise ConfigError("action %s: url is required" % name)
        self.url = cfg["url"].rstrip("/")
        self.key = secret(cfg, "api_key", required=True, where="action %s" % name)
        self.timeout = float(cfg.get("timeout", 20))
        state.setdefault("ours", False)

    def _call(self, mode, **extra):
        query = dict(mode=mode, output="json", apikey=self.key, **extra)
        url = "%s/api?%s" % (self.url, urllib.parse.urlencode(query))
        try:
            with urllib.request.urlopen(url, timeout=self.timeout) as resp:
                answer = json.load(resp)
        except (urllib.error.URLError, OSError, ValueError) as e:
            # str(e) can hold the URL, and the URL holds the API key.
            raise ActionError("sabnzbd %s failed: %s" % (mode, type(e).__name__))
        if isinstance(answer, dict) and answer.get("status") is False:
            raise ActionError("sabnzbd %s was refused: %s" % (mode, answer.get("error")))
        return answer

    def engage(self, reason, now):
        if self.engaged:
            return
        queue = self._call("queue", limit=0).get("queue") or {}
        ours = not queue.get("paused")
        self.state["ours"] = ours
        self.state["engaged"] = True
        self.save()  # before the pause
        if ours:
            self._call("pause")
            log("%s: paused the queue (%s)" % (self.name, reason))
        else:
            log("%s: the queue was already paused, leaving it alone (%s)"
                % (self.name, reason))
        self.engaged = True  # only now: a failed pause is tried again

    def release(self, reason, now):
        if self.state.get("ours"):
            self._call("resume")
            log("%s: resumed the queue (%s)" % (self.name, reason))
        self.state["ours"] = False
        self.engaged = self.state["engaged"] = False
        self.save()

    def summary(self):
        if not self.engaged:
            return "queue running"
        return "queue paused" if self.state.get("ours") else "queue paused by the user"
