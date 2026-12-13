"""Where the governor keeps what it must remember across a restart.

The state is one small JSON document: a dictionary per action. It matters
most for actions that change something a user could also have changed, such
as stopping torrents. Without it, a restart during playback would lose the
list of what the governor stopped, and those things would stay stopped.
"""
import json
import os
import tempfile

from .ceph import ceph
from .util import ActionError, ConfigError, log


class MemoryStore:
    """Nothing survives a restart. For tests and for trying things out."""

    def __init__(self):
        self.data = {}

    def load(self):
        return json.loads(json.dumps(self.data))

    def save(self, data):
        self.data = json.loads(json.dumps(data))


class FileStore:
    """A JSON file. Put it on a volume that outlives the container."""

    def __init__(self, path):
        self.path = path

    def load(self):
        try:
            with open(self.path) as fh:
                return json.load(fh)
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as e:
            log("WARN state file %s is not readable, starting fresh: %s" % (self.path, e))
            return {}

    def save(self, data):
        directory = os.path.dirname(self.path) or "."
        try:
            # Write beside the target, then rename: a crash in the middle
            # leaves the old file, never half of a new one.
            fd, tmp = tempfile.mkstemp(dir=directory, prefix=".state-")
            with os.fdopen(fd, "w") as fh:
                json.dump(data, fh)
            os.replace(tmp, self.path)
        except OSError as e:
            raise ActionError("cannot write state file %s: %s" % (self.path, e))


class CephKeyStore:
    """A key in the Ceph config-key store. Needs no volume."""

    def __init__(self, key, runner=ceph):
        self.key = key
        self.ceph = runner

    def load(self):
        try:
            return json.loads(self.ceph("config-key", "get", self.key))
        except (ActionError, ValueError):
            return {}

    def save(self, data):
        # Through a file: a long list is too much to trust to argv.
        with tempfile.NamedTemporaryFile("w", suffix=".json") as fh:
            json.dump(data, fh)
            fh.flush()
            self.ceph("config-key", "set", self.key, "-i", fh.name)


def make_store(cfg):
    kind = cfg.get("type", "file")
    if kind == "memory":
        return MemoryStore()
    if kind == "file":
        return FileStore(cfg.get("path", "/state/state.json"))
    if kind == "ceph-config-key":
        return CephKeyStore(cfg.get("key", "playback-governor/state"))
    raise ConfigError("state.type must be file, ceph-config-key or memory, not %r" % kind)
