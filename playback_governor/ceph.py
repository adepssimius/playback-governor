"""Run the ceph command line tool."""
import subprocess

from .util import ActionError


def ceph(*args, timeout=60):
    """Run a ceph command and return its stdout. Raises ActionError."""
    try:
        out = subprocess.run(("ceph",) + args, capture_output=True, text=True,
                             timeout=timeout)
    except FileNotFoundError:
        raise ActionError("the ceph command is not in this image; "
                          "use a ceph-vNN image tag, such as ceph-v19")
    except subprocess.TimeoutExpired:
        raise ActionError("ceph %s timed out after %ds" % (" ".join(args), timeout))
    if out.returncode != 0:
        raise ActionError("ceph %s failed: %s" % (" ".join(args), out.stderr.strip()))
    return out.stdout
