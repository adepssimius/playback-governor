"""A minimal Prometheus text-format registry and HTTP endpoint."""
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer


class Metrics:
    def __init__(self):
        self.lock = threading.Lock()
        self.values = {}  # (name, ((label, value), ...)) -> number

    @staticmethod
    def _key(name, labels):
        return (name, tuple(sorted((labels or {}).items())))

    def set(self, name, value, labels=None):
        with self.lock:
            self.values[self._key(name, labels)] = value

    def bump(self, name, labels=None):
        key = self._key(name, labels)
        with self.lock:
            self.values[key] = self.values.get(key, 0) + 1

    def drop(self, name):
        """Remove every series of one metric, before it is set again."""
        with self.lock:
            for key in [k for k in self.values if k[0] == name]:
                del self.values[key]

    def get(self, name, labels=None, default=None):
        with self.lock:
            return self.values.get(self._key(name, labels), default)

    def render(self):
        with self.lock:
            lines = []
            for (name, labels), value in sorted(self.values.items()):
                if labels:
                    text = ",".join('%s="%s"' % (k, str(v).replace('"', "'"))
                                    for k, v in labels)
                    lines.append("%s{%s} %s" % (name, text, value))
                else:
                    lines.append("%s %s" % (name, value))
            return "\n".join(lines) + "\n"


def serve(metrics, port):
    """Serve /metrics forever. Run it in a daemon thread."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path not in ("/metrics", "/", "/healthz"):
                self.send_response(404)
                self.end_headers()
                return
            body = metrics.render().encode()
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; version=0.0.4")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                # A liveness probe closes the connection as soon as it has the
                # status line. That is not an error.
                pass

        def handle_one_request(self):
            try:
                BaseHTTPRequestHandler.handle_one_request(self)
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True

        def log_message(self, *args):
            pass

    HTTPServer(("", port), Handler).serve_forever()
