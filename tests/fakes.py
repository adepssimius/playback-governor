"""Fake Emby, qBittorrent, SABnzbd and Ceph for the tests."""
import json
import threading
import urllib.parse
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

from playback_governor.util import ActionError


class FakeWorld:
    """One HTTP server that plays every service, on a free local port."""

    def __init__(self):
        self.sessions = []           # what /Sessions returns
        self.headers = {}            # headers of the last /Sessions request
        self.torrents = {}           # hash -> {"state": ..., "force_start": ...}
        self.api_version = "2.11.2"  # qBittorrent 5
        self.fail = set()            # path fragments that answer HTTP 500
        self.calls = []              # (path, hashes) of each qBittorrent POST
        self.sab_paused = False
        self.sab_calls = []
        world = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send(self, obj, code=200, raw=False):
                body = obj.encode() if raw else json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def failing(self):
                if any(f in self.path for f in world.fail):
                    self.send({}, code=500)
                    return True
                return False

            def do_GET(self):
                if self.failing():
                    return
                url = urllib.parse.urlparse(self.path)
                query = urllib.parse.parse_qs(url.query)
                if url.path == "/Sessions":
                    world.headers = dict(self.headers)
                    self.send(world.sessions)
                elif url.path == "/api/v2/app/webapiVersion":
                    self.send(world.api_version, raw=True)
                elif url.path == "/api/v2/torrents/info":
                    done = query.get("filter") == ["completed"]
                    self.send([dict(hash=h, **t) for h, t in world.torrents.items()
                               if not done or t["state"].endswith("UP")
                               or t["state"] == "uploading"])
                elif url.path == "/api":
                    mode = query["mode"][0]
                    world.sab_calls.append(mode)
                    if query.get("apikey") != ["sabkey"]:
                        self.send({"status": False, "error": "API Key Incorrect"})
                    elif mode == "queue":
                        self.send({"queue": {"paused": world.sab_paused}})
                    else:
                        world.sab_paused = mode == "pause"
                        self.send({"status": True})
                else:
                    self.send({}, code=404)

            def do_POST(self):
                if self.failing():
                    return
                length = int(self.headers.get("Content-Length", 0))
                form = urllib.parse.parse_qs(self.rfile.read(length).decode())
                verb = self.path.rsplit("/", 1)[-1]
                hashes = form.get("hashes", [""])[0].split("|")
                world.calls.append((verb, hashes))
                stopped = "stoppedUP" if world.api_version >= "2.11" else "pausedUP"
                for h in hashes:
                    t = world.torrents.get(h)
                    if not t:
                        continue
                    if verb in ("stop", "pause"):
                        if t["state"] == "downloading":
                            t["state"] = stopped.replace("UP", "DL")
                        else:
                            t["state"] = stopped
                        t["force_start"] = False
                    elif verb in ("start", "resume"):
                        t["state"] = "downloading" if t["state"].endswith("DL") else "stalledUP"
                    elif verb == "setForceStart":
                        t["state"], t["force_start"] = "forcedUP", True
                self.send("Ok.", raw=True)

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d" % self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def play(self, *mbps, paused=False):
        """Set the playing sessions, one per bitrate in Mb/s."""
        self.sessions = [
            {"NowPlayingItem": {"MediaSources": [{"Bitrate": m * 1e6}]},
             "PlayState": {"PlayMethod": "DirectPlay", "IsPaused": paused}}
            for m in mbps]

    def states(self):
        return {h: t["state"] for h, t in self.torrents.items()}


class FakeCeph:
    """Stands in for the ceph command."""

    def __init__(self):
        self.flags = set()
        self.keys = {}
        self.ages = [1.0, 2.0]  # days since each PG's last deep scrub
        self.fail = set()       # first words of commands that must fail
        self.calls = []

    def __call__(self, *args, timeout=60):
        self.calls.append(args)
        if args[0] in self.fail or " ".join(args[:2]) in self.fail:
            raise ActionError("ceph %s failed: test" % " ".join(args))
        if args[:2] == ("osd", "dump"):
            return json.dumps({"flags_set": sorted(self.flags)})
        if args[:2] in (("osd", "set"), ("osd", "unset")):
            (self.flags.add if args[1] == "set" else self.flags.discard)(args[2])
            return ""
        if args[:2] == ("config", "get"):
            return "604800\n"
        if args[:2] == ("pg", "dump"):
            now = datetime.now(timezone.utc)
            return json.dumps({"pg_stats": [
                {"last_deep_scrub_stamp":
                 (now - timedelta(days=d)).strftime("%Y-%m-%dT%H:%M:%S.%f+0000")}
                for d in self.ages]})
        if args[:2] == ("config-key", "get"):
            if args[2] not in self.keys:
                raise ActionError("no such key")
            return self.keys[args[2]]
        if args[:2] == ("config-key", "set"):
            with open(args[4]) as fh:
                self.keys[args[2]] = fh.read()
            return ""
        raise AssertionError("unexpected ceph call: %r" % (args,))


class Clock:
    def __init__(self):
        self.now = 1000000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds
