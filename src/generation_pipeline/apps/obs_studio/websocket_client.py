from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import struct
import uuid
from typing import Any


def _read_exact(sock: socket.socket, length: int) -> bytes:
    chunks = []
    remaining = length
    while remaining:
        chunk = sock.recv(remaining)
        if not chunk:
            raise ConnectionError("websocket closed while reading a frame")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


class OBSWebSocketClient:
    def __init__(self, host: str, port: int, password: str, timeout: float = 15.0):
        if host not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("OBS adapter only permits loopback websocket connections")
        self.host = host
        self.port = int(port)
        self.password = password
        self.timeout = float(timeout)
        self.sock: socket.socket | None = None

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()

    def connect(self) -> None:
        sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        sock.settimeout(self.timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        request = (
            f"GET / HTTP/1.1\r\nHost: {self.host}:{self.port}\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        )
        sock.sendall(request.encode("ascii"))
        response = b""
        while b"\r\n\r\n" not in response:
            response += sock.recv(4096)
            if len(response) > 65536:
                raise ConnectionError("oversized websocket handshake")
        header = response.split(b"\r\n\r\n", 1)[0].decode("latin1")
        if not header.startswith("HTTP/1.1 101"):
            raise ConnectionError(f"websocket upgrade failed: {header.splitlines()[0]}")
        expected = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
        ).decode("ascii")
        if f"Sec-WebSocket-Accept: {expected}".lower() not in header.lower():
            raise ConnectionError("invalid websocket accept key")
        self.sock = sock
        hello = self.receive_json()
        if hello.get("op") != 0:
            raise ConnectionError("obs-websocket Hello was not received")
        identify = {"rpcVersion": 1}
        authentication = hello.get("d", {}).get("authentication")
        if authentication:
            secret = base64.b64encode(
                hashlib.sha256(
                    (self.password + authentication["salt"]).encode("utf-8")
                ).digest()
            ).decode("ascii")
            identify["authentication"] = base64.b64encode(
                hashlib.sha256(
                    (secret + authentication["challenge"]).encode("utf-8")
                ).digest()
            ).decode("ascii")
        self.send_json({"op": 1, "d": identify})
        identified = self.receive_json()
        if identified.get("op") != 2:
            raise ConnectionError(f"obs-websocket identification failed: {identified}")

    def close(self) -> None:
        if self.sock is not None:
            try:
                self._send_frame(0x8, b"")
            except OSError:
                pass
            self.sock.close()
            self.sock = None

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        if self.sock is None:
            raise ConnectionError("websocket is not connected")
        mask = os.urandom(4)
        length = len(payload)
        if length < 126:
            header = struct.pack("!BB", 0x80 | opcode, 0x80 | length)
        elif length < 65536:
            header = struct.pack("!BBH", 0x80 | opcode, 0x80 | 126, length)
        else:
            header = struct.pack("!BBQ", 0x80 | opcode, 0x80 | 127, length)
        masked = bytes(value ^ mask[index % 4] for index, value in enumerate(payload))
        self.sock.sendall(header + mask + masked)

    def _receive_frame(self) -> tuple[bool, int, bytes]:
        if self.sock is None:
            raise ConnectionError("websocket is not connected")
        first, second = _read_exact(self.sock, 2)
        final = bool(first & 0x80)
        opcode = first & 0x0F
        masked = bool(second & 0x80)
        length = second & 0x7F
        if length == 126:
            length = struct.unpack("!H", _read_exact(self.sock, 2))[0]
        elif length == 127:
            length = struct.unpack("!Q", _read_exact(self.sock, 8))[0]
        mask = _read_exact(self.sock, 4) if masked else None
        payload = _read_exact(self.sock, length)
        if mask:
            payload = bytes(value ^ mask[index % 4] for index, value in enumerate(payload))
        return final, opcode, payload

    def send_json(self, value: dict[str, Any]) -> None:
        self._send_frame(0x1, json.dumps(value, separators=(",", ":")).encode("utf-8"))

    def receive_json(self) -> dict[str, Any]:
        fragments = []
        text_opcode = None
        while True:
            final, opcode, payload = self._receive_frame()
            if opcode == 0x8:
                raise ConnectionError("websocket server closed the connection")
            if opcode == 0x9:
                self._send_frame(0xA, payload)
                continue
            if opcode in {0x1, 0x2}:
                text_opcode = opcode
                fragments = [payload]
            elif opcode == 0x0 and text_opcode is not None:
                fragments.append(payload)
            else:
                continue
            if final:
                if text_opcode != 0x1:
                    raise ConnectionError("binary obs-websocket message is unsupported")
                value = json.loads(b"".join(fragments).decode("utf-8"))
                if not isinstance(value, dict):
                    raise ConnectionError("obs-websocket JSON object required")
                return value

    def call(self, request_type: str, request_data: dict[str, Any]) -> dict[str, Any]:
        request_id = str(uuid.uuid4())
        self.send_json(
            {
                "op": 6,
                "d": {
                    "requestType": request_type,
                    "requestId": request_id,
                    "requestData": request_data,
                },
            }
        )
        while True:
            response = self.receive_json()
            if response.get("op") != 7:
                continue
            data = response.get("d", {})
            if data.get("requestId") != request_id:
                continue
            return data
