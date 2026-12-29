#!/usr/bin/env python3
"""A stand-in for audiocpp_server and whisper-server that starts in no time and makes a short tone.

What it was asked is written to the file in VOICE_LOG. Words in the text change what it does:
  "chip fails"   fails as long as it runs with Vulkan
  "crash"        ends in the middle of the work
  "refuse"       refuses the text
"""

import io
import json
import os
import signal
import sys
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def option(name: str) -> str:
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else ""


def log(what: dict[str, object]) -> None:
    with open(os.environ["VOICE_LOG"], "a", encoding="utf-8") as file:
        file.write(json.dumps(what, ensure_ascii=False) + "\n")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args: object) -> None:
        """Say nothing."""

    def _send(self, status: int, body: bytes, kind: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self._send(200 if self.path == "/health" else 404, b"{}")

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path == "/v1/audio/speech":
            asked = json.loads(body)
            log({"say": asked["input"], "voice": asked["voice"], "language": asked["language"], "speed": asked["speed"], "on": option("--backend")})
            if "crash" in asked["input"]:
                print("error: out of memory", flush=True)
                os._exit(1)
            if "refuse" in asked["input"]:
                return self._send(400, b'{"error": {"message": "text is too strange"}}')
            if "chip fails" in asked["input"] and option("--backend") == "vulkan":
                return self._send(500, b'{"error": "ErrorDeviceLost"}')
            out = io.BytesIO()
            with wave.open(out, "wb") as file:
                file.setnchannels(1)
                file.setsampwidth(2)
                file.setframerate(24000)
                file.writeframes(bytes(4800))
            return self._send(200, out.getvalue(), "audio/wav")
        log({"heard": len(body), "at": self.path, "language": "hi" if b'name="language"\r\n\r\nhi' in body else ""})
        return self._send(200, json.dumps({"text": os.environ.get("VOICE_HEARD", " Hello there. ")}).encode())


def main() -> None:
    if "--help" in sys.argv:
        print("--host --port --config")
        return
    log({"started": os.path.basename(sys.argv[0]), "with": sys.argv[1:]})
    signal.signal(signal.SIGTERM, lambda *_: os._exit(0))
    ThreadingHTTPServer(("127.0.0.1", int(option("--port"))), Handler).serve_forever()


if __name__ == "__main__":
    main()
