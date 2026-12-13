"""Command line entry point: python -m playback_governor"""
import argparse
import os
import signal
import sys
import threading

from . import __version__
from .config import load
from .core import Governor
from .metrics import Metrics, serve
from .state import make_store
from .util import ConfigError, log


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="playback-governor",
        description="Hold back background work while a media server is playing.")
    parser.add_argument(
        "-c", "--config",
        default=os.environ.get("PLAYBACK_GOVERNOR_CONFIG",
                               "/etc/playback-governor/config.yaml"))
    parser.add_argument("--check", action="store_true",
                        help="read the configuration, report errors, and exit")
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args(argv)

    metrics = Metrics()
    try:
        cfg = load(args.config)
        governor = Governor(cfg, make_store(cfg["state"]), metrics)
    except ConfigError as e:
        log("FATAL %s" % e)
        return 2
    if args.check:
        log("configuration is valid: %d source(s), %d action(s)"
            % (len(governor.sources), len(governor.actions)))
        return 0

    log("playback-governor %s: sources %s; actions %s" % (
        __version__, ", ".join(s.name for s in governor.sources),
        ", ".join(a.name for a in governor.actions)))
    if cfg["metrics_port"]:
        threading.Thread(target=serve, args=(metrics, int(cfg["metrics_port"])),
                         daemon=True).start()

    stopping = threading.Event()

    def on_signal(signum, _frame):
        log("signal %d, stopping" % signum)
        stopping.set()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    governor.start()
    while not stopping.is_set():
        try:
            governor.tick()
        except Exception as e:  # one bad poll must not end the process
            log("ERROR poll failed: %s: %s" % (type(e).__name__, e))
            metrics.bump("playback_governor_poll_errors_total")
        stopping.wait(float(cfg["poll_interval"]))
    governor.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
