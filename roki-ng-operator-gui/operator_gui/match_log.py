"""Forward diagnostics independently of the UDP player session."""
import json
import queue
import threading
import time
import urllib.request
from urllib.error import HTTPError, URLError


class MatchLog:
    def __init__(self):
        self.events = queue.Queue(maxsize=256)
        threading.Thread(target=self._send, daemon=True, name="fpv-match-log").start()

    def add(self, host, port, level, message):
        try:
            self.events.put_nowait((host, dict(port=port, level=level, message=str(message)[:800],
                                               client_ms=int(time.time()*1000))))
        except queue.Full:
            pass  # Keep the operator responsive during network outages.

    def _send(self):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        while True:
            host, event = self.events.get()
            request = urllib.request.Request(f"http://{host}:8088/api/fpv-logs",
                                             data=json.dumps(event, ensure_ascii=False).encode(),
                                             headers={"Content-Type": "application/json"})
            for delay in (1, 2, 4):
                try:
                    with opener.open(request, timeout=2):
                        break
                except HTTPError as exc:
                    if exc.code < 500:
                        break
                except (URLError, OSError, ValueError):
                    pass
                time.sleep(delay)
