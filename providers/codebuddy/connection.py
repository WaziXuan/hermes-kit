"""Persistent ACP JSON-RPC transport for a CodeBuddy process."""
from __future__ import annotations

import json
import queue
import threading
import time
from collections import deque
from typing import Any

from agent import acp_client as _acp


class CodeBuddyConnection:
    def __init__(self, owner: Any):
        self._owner = owner
        self._proc = owner._spawn()
        self._closed = threading.Event()
        self._close_lock = threading.Lock()
        self._inbox: queue.Queue = queue.Queue(maxsize=1024)
        self._stderr: deque[str] = deque(maxlen=40)
        self._next_id = 0
        self._stdout_thread = threading.Thread(target=self._read_stdout, daemon=True)
        self._stderr_thread = threading.Thread(target=self._read_stderr, daemon=True)
        self._stdout_thread.start()
        self._stderr_thread.start()

    @property
    def alive(self) -> bool:
        return not self._closed.is_set() and self._proc.poll() is None

    def _read_stdout(self) -> None:
        try:
            for line in self._proc.stdout or ():
                try:
                    msg = json.loads(line)
                except (ValueError, TypeError):
                    continue
                if not isinstance(msg, dict):
                    continue
                while not self._closed.is_set():
                    try:
                        self._inbox.put(msg, timeout=0.1)
                        break
                    except queue.Full:
                        continue
        except (OSError, ValueError):
            pass

    def _read_stderr(self) -> None:
        try:
            for line in self._proc.stderr or ():
                self._stderr.append(line.rstrip())
        except (OSError, ValueError):
            pass

    def initialize(self, deadline: float) -> dict:
        self.request('initialize', _acp._INITIALIZE_PARAMS, deadline=deadline)
        session = self.request('session/new', {'cwd': self._owner._acp_cwd, 'mcpServers': []}, deadline=deadline)
        if not isinstance(session, dict) or not str(session.get('sessionId') or '').strip():
            raise RuntimeError(f'{self._owner.label} did not return a sessionId.')
        return session

    def request(self, method: str, params: Any, *, deadline: float,
                text_parts: list[str] | None = None, reasoning_parts: list[str] | None = None) -> Any:
        if self._closed.is_set():
            raise RuntimeError(f'{self._owner.label} connection is closed.')
        remaining = deadline - time.monotonic()
        timeout_message = f'Timed out waiting for {self._owner.label} response to {method}.'
        if remaining <= 0:
            raise TimeoutError(timeout_message)
        expired = threading.Event()

        def expire():
            expired.set()
            self.close()

        # The pipe can block while writing either the request or a reply to the CLI.
        # Ending the child also unblocks those writes when no response loop can run.
        timer = threading.Timer(remaining, expire)
        timer.daemon = True
        timer.start()
        try:
            return self._exchange(method, params, deadline, timeout_message, text_parts, reasoning_parts)
        except (RuntimeError, OSError, ValueError) as exc:
            if expired.is_set() or isinstance(exc, TimeoutError):
                self.close()
                raise TimeoutError(timeout_message) from exc
            raise
        finally:
            timer.cancel()

    def _exchange(self, method, params, deadline, timeout_message, text_parts, reasoning_parts):
        self._next_id += 1
        request_id = self._next_id
        if self._proc.stdin is None:
            raise RuntimeError(f'{self._owner.label} process has no stdin.')
        self._proc.stdin.write(json.dumps({'jsonrpc': '2.0', 'id': request_id, 'method': method, 'params': params}) + '\n')
        self._proc.stdin.flush()
        while True:
            if self._closed.is_set():
                raise RuntimeError(f'{self._owner.label} connection is closed.')
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(timeout_message)
            try:
                msg = self._inbox.get(timeout=min(0.1, remaining))
            except queue.Empty:
                if self._proc.poll() is not None:
                    self._stderr_thread.join(timeout=0.5)
                    stderr = '\n'.join(self._stderr).strip()
                    vendor = self._owner.early_exit_error(stderr)
                    raise RuntimeError(vendor or f'{self._owner.label} process exited early: {stderr or f"exit code {self._proc.returncode}"}')
                continue
            if self._owner._handle_server_message(msg, process=self._proc, cwd=self._owner._acp_cwd,
                    text_parts=text_parts, reasoning_parts=reasoning_parts, allow_file_requests=False):
                continue
            if msg.get('id') != request_id:
                continue
            if 'error' in msg:
                raise RuntimeError(self._owner._request_error(method, msg.get('error') or {}))
            return msg.get('result')

    def close(self) -> None:
        with self._close_lock:
            if self._closed.is_set():
                return
            self._closed.set()
            self._owner._release_process(self._proc)
        self._stdout_thread.join(timeout=0.5)
        self._stderr_thread.join(timeout=0.5)
