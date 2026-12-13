"""Read and check the configuration file."""
import yaml

from .util import ConfigError

DEFAULTS = {
    "poll_interval": 20,
    "release_grace": 180,
    "heartbeat_interval": 300,
    "metrics_port": 9090,
}


def load(path):
    try:
        with open(path) as fh:
            cfg = yaml.safe_load(fh) or {}
    except OSError as e:
        raise ConfigError("cannot read %s: %s" % (path, e))
    except yaml.YAMLError as e:
        raise ConfigError("%s is not valid YAML: %s" % (path, e))
    if not isinstance(cfg, dict):
        raise ConfigError("%s must be a mapping at the top level" % path)
    for key, value in DEFAULTS.items():
        cfg.setdefault(key, value)
    cfg.setdefault("state", {})
    for section in ("sources", "actions"):
        items = cfg.get(section)
        if not isinstance(items, list) or not items:
            raise ConfigError("%s: at least one entry is required" % section)
        names = set()
        for item in items:
            if not isinstance(item, dict) or not item.get("type"):
                raise ConfigError("%s: every entry needs a type" % section)
            item.setdefault("name", item["type"])
            if item["name"] in names:
                raise ConfigError("%s: the name %r is used twice; give each entry "
                                  "its own name" % (section, item["name"]))
            names.add(item["name"])
    return cfg
