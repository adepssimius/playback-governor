"""Media servers: where the governor learns that something is playing."""
import json
import urllib.error
import urllib.request

from .util import ConfigError, log, secret


class Session:
    """One stream that is playing right now (not paused)."""

    def __init__(self, source, bitrate, method):
        self.source = source
        self.bitrate = bitrate  # bits per second read from disk, 0 if unknown
        self.method = method    # DirectPlay, DirectStream, Transcode, Unknown


def source_bitrate(session):
    """Bits per second this session reads from disk, 0 if unknown.

    A transcode has a lower output bitrate, but the disk still serves the
    source file. The source bitrate is what competes with background work.
    """
    item = session.get("NowPlayingItem") or {}
    for src in item.get("MediaSources") or []:
        if src.get("Bitrate"):
            return float(src["Bitrate"])
    return float(item.get("Bitrate") or 0)


class EmbySource:
    """Emby or Jellyfin. Both answer GET /Sessions with the same fields."""

    def __init__(self, cfg):
        self.name = cfg.get("name") or cfg.get("type")
        self.kind = cfg.get("type")
        if not cfg.get("url"):
            raise ConfigError("source %s: url is required" % self.name)
        self.url = cfg["url"].rstrip("/")
        self.key = secret(cfg, "api_key", required=True, where="source %s" % self.name)
        self.timeout = float(cfg.get("timeout", 5))
        self.warned = False

    def poll(self):
        """Return (list of Session, up). `up` is False if the query failed."""
        req = urllib.request.Request(self.url + "/Sessions")
        if self.kind == "jellyfin":
            req.add_header("Authorization", 'MediaBrowser Token="%s"' % self.key)
        else:
            req.add_header("X-Emby-Token", self.key)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = json.load(resp)
        except (urllib.error.URLError, ValueError, OSError) as e:
            if not self.warned:  # once per outage, not once per poll
                log("WARN source %s: sessions query failed: %s" % (self.name, e))
                self.warned = True
            return [], False
        if self.warned:
            log("source %s: sessions query works again" % self.name)
            self.warned = False
        sessions = []
        for sess in raw:
            if not sess.get("NowPlayingItem"):
                continue
            state = sess.get("PlayState") or {}
            if state.get("IsPaused"):
                continue
            sessions.append(Session(self.name, source_bitrate(sess),
                                    state.get("PlayMethod") or "Unknown"))
        return sessions, True


SOURCE_TYPES = {"emby": EmbySource, "jellyfin": EmbySource}


def make_source(cfg):
    kind = cfg.get("type")
    if kind not in SOURCE_TYPES:
        raise ConfigError("source type must be one of %s, not %r"
                          % (", ".join(sorted(SOURCE_TYPES)), kind))
    return SOURCE_TYPES[kind](cfg)
