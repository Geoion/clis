"""Cancellable reads for a streaming HTTP response."""

from __future__ import annotations

import queue
import threading
from typing import Callable, Generator, Optional

StopFn = Optional[Callable[[], bool]]


def iter_cancellable_lines(
    response,
    stop: StopFn = None,
    interval: float = 0.25,
) -> Generator[bytes, None, None]:
    """Yield response lines and return as soon as ``stop`` is true.

    ``iter_lines`` blocks until the next line. A reader thread plus a short
    queue wait lets cancel land during prefill, before the first token.
    """
    pending: queue.Queue = queue.Queue()

    def reader() -> None:
        try:
            for line in response.iter_lines():
                pending.put(("line", line))
        except Exception as exc:  # noqa: BLE001 - surfaced to the caller
            pending.put(("error", exc))
        finally:
            pending.put(("end", None))

    worker = threading.Thread(target=reader, name="clis-stream-reader", daemon=True)
    worker.start()
    cancelled = False
    try:
        while True:
            if stop and stop():
                cancelled = True
                try:
                    response.close()
                except Exception:
                    pass
                return
            try:
                kind, payload = pending.get(timeout=interval)
            except queue.Empty:
                continue
            if kind == "end":
                return
            if kind == "error":
                if stop and stop():
                    cancelled = True
                    return
                raise payload
            yield payload
    finally:
        if cancelled:
            try:
                response.close()
            except Exception:
                pass
