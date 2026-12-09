"""Small, disposable services that produce real Docker incidents for demos."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import sys
import time


class UnhealthyHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(503)
        self.end_headers()
        self.wfile.write(b"simulated dependency unavailable\n")

    def log_message(self, _format: str, *_args: object) -> None:
        print(
            "ERROR DependencyError: simulated downstream database connection refused",
            flush=True,
        )


def main(mode: str) -> None:
    if mode == "exception":
        print("Starting demo checkout service", flush=True)
        raise RuntimeError("required DATABASE_URL is missing from deployment configuration")

    if mode == "unhealthy":
        print("Starting demo service with simulated database outage", flush=True)
        ThreadingHTTPServer(("0.0.0.0", 8080), UnhealthyHandler).serve_forever()
        return

    if mode == "memory":
        cache = bytearray(160 * 1024 * 1024)
        for offset in range(0, len(cache), 4096):
            cache[offset] = 1
        print("ERROR CachePressure: demo cache is holding 160 MiB", flush=True)
        while True:
            time.sleep(60)

    raise SystemExit(f"unknown demo mode: {mode}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "")
