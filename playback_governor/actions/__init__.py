"""The things the governor can hold back."""
from ..util import ConfigError
from .ceph_scrub import CephScrubAction
from .qbittorrent import QbittorrentAction
from .sabnzbd import SabnzbdAction

ACTION_TYPES = {
    CephScrubAction.type: CephScrubAction,
    QbittorrentAction.type: QbittorrentAction,
    SabnzbdAction.type: SabnzbdAction,
}


def make_action(cfg, state, save):
    kind = cfg.get("type")
    if kind not in ACTION_TYPES:
        raise ConfigError("action type must be one of %s, not %r"
                          % (", ".join(sorted(ACTION_TYPES)), kind))
    return ACTION_TYPES[kind](cfg.get("name") or kind, cfg, state, save)
