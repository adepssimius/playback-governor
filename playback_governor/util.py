"""Small helpers shared by every module."""
import os
import sys
from datetime import datetime, timezone


class ConfigError(Exception):
    """The configuration file is wrong. Fatal at startup."""


class ActionError(Exception):
    """An action could not do its work this time. Logged, then retried."""


def log(msg):
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    print("%s %s" % (stamp, msg), file=sys.stdout, flush=True)


def secret(cfg, key, required=False, where="config"):
    """Read a secret from `key`, `key_file` or `key_env`, in that order.

    A file is the form to prefer: it works with Kubernetes Secrets and Docker
    secrets, and the value never appears in the configuration file.
    """
    if cfg.get(key):
        return str(cfg[key]).strip()
    path = cfg.get(key + "_file")
    if path:
        try:
            with open(path) as fh:
                return fh.read().strip()
        except OSError as e:
            raise ConfigError("%s: cannot read %s_file %s: %s" % (where, key, path, e))
    env = cfg.get(key + "_env")
    if env:
        value = os.environ.get(env, "").strip()
        if value:
            return value
        raise ConfigError("%s: environment variable %s is empty" % (where, env))
    if required:
        raise ConfigError("%s: one of %s, %s_file or %s_env is required"
                          % (where, key, key, key))
    return ""
