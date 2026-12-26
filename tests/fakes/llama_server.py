#!/usr/bin/env python3
"""A stand-in for llama-server that starts in no time. It behaves like the real one where the
app looks: help text, loading progress, health, properties, memory table, streaming and errors.

Special words in the chat template file or alias change what it does:
  "crash-on-load"   ends with an out-of-memory message
  "crash-on-ask"    ends in the middle of an answer
  "slow-load"       takes a second to load
  "slow-save"       takes a moment to write its chats when it ends
  "sleepy"          says that it is asleep

With --cache-disk it writes a file there when it is asked to end, as the real one does.
"""

import json
import os
import signal
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HELP = """----- common params -----

-h,    --help, --usage                  print usage and exit
-c,    --ctx-size N                     size of the prompt context
-t,    --threads N                      number of CPU threads
-b,    --batch-size N                   logical maximum batch size
-ub,   --ubatch-size N                  physical maximum batch size
-ngl,  --gpu-layers, --n-gpu-layers N   layers to store in VRAM
-kvo,  --kv-offload, -nkvo, --no-kv-offload
                                        whether to enable KV cache offloading
--mmap, --no-mmap                       DEPRECATED
-lm,   --load-mode MODE                 model loading mode
-lzm,  --lazy-mode MODE                 on-demand reading
-fa,   --flash-attn [on|off|auto]       set Flash Attention use
-ctk,  --cache-type-k TYPE              KV cache data type for K
-ctv,  --cache-type-v TYPE              KV cache data type for V
-np,   --parallel N                     number of server slots
-a,    --alias STRING                   set model name aliases
-s,    --seed SEED                      RNG seed
-lv,   --verbosity, --log-verbosity N   Set the verbosity threshold
--override-kv KEY=TYPE:VALUE            override model metadata
--mmproj FILE                           vision file
--jinja, --no-jinja                     use jinja
-cram, --cache-ram N|auto               set the maximum cache size in MiB
--sleep-idle-seconds SECONDS            idle seconds before sleeping
--cache-disk PATH                       save prompts to disk
--cache-disk-max-size N                 set the maximum disk cache size in MiB
--chat-template-file FILE               custom template
--spec-type none,draft-simple,draft-mtp,ngram-mod,ngram-cache
-md,   --spec-draft-model FNAME         draft model
-lcd,  --lookup-cache-dynamic FNAME     path to dynamic lookup cache
--no-webui                              disable the page
--list-devices                          print list of available devices and exit
--host HOST                             address
--port PORT                             port
-m,    --model FNAME                    model
"""

LOADED = threading.Event()
PROGRESS = [0.0]
ARGS: dict[str, str] = {}


def log(text: str) -> None:
    print(text, flush=True)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args: object) -> None:
        pass

    def _allowed(self) -> bool:
        if self.headers.get("Authorization") == f"Bearer {os.environ.get('LLAMA_API_KEY')}":
            return True
        self._json({"error": {"message": "Invalid API Key"}}, 401)
        return False

    def _json(self, body: object, status: int = 200) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _stream(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()

    def _event(self, body: object) -> None:
        self.wfile.write(f"data: {json.dumps(body)}\n\n".encode())
        self.wfile.flush()

    def do_GET(self) -> None:
        if self.path == "/health":
            self._json({"status": "ok"} if LOADED.is_set() else {"error": {}}, 200 if LOADED.is_set() else 503)
        elif not self._allowed():
            return
        elif self.path == "/props":
            size = int(ARGS.get("--ctx-size", "0"))
            self._json({"default_generation_settings": {"n_ctx": size}, "is_sleeping": "sleepy" in ARGS["--alias"]})
        elif self.path == "/models/sse":
            self._stream()
            while not LOADED.is_set():
                self._event({"event": "status_change", "data": {"status": "loading", "progress": {"value": PROGRESS[0]}}})
                time.sleep(0.02)
            self.close_connection = True
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or "{}")
        if not self._allowed():
            return
        if self.path == "/completion":  # fast with the processor's help, slow without
            layers, threads = ARGS.get("--n-gpu-layers"), int(ARGS.get("--threads") or 2)
            write = 3.0 if layers == "all" else 10.0 - abs(threads - 6)
            self._json({"timings": {"prompt_per_second": 40.0, "predicted_per_second": write}})
            return
        self._stream()
        if body.get("return_progress"):
            self._event({"choices": [], "prompt_progress": {"total": 10, "cache": 0, "processed": 5, "time_ms": 50}})
        self._event({"choices": [{"delta": {"content": f"Hello from {ARGS['--alias']}"}}]})
        if "crash-on-ask" in ARGS["--alias"]:
            log("GGML_ASSERT failed: ErrorDeviceLost")
            os.kill(os.getpid(), signal.SIGKILL)
        kwargs = json.dumps(body.get("chat_template_kwargs"))
        if "temperature" in body:
            kwargs += json.dumps({"temperature": body["temperature"]})
        if "speculative.n_max" in body:
            kwargs += json.dumps({"speculative.n_max": body["speculative.n_max"]})
        self._event({"choices": [{"delta": {"content": f" {kwargs}"}, "finish_reason": "stop"}]})
        # Real llama-server (b13368/b13712) ignores per-request speculative.n_max; drafting is launch-time only.
        guessed = 3 if ARGS.get("--spec-type") else 0
        self._event(
            {
                "choices": [],
                "usage": {"prompt_tokens": 10, "completion_tokens": 4},
                "timings": {
                    "prompt_n": 10, "prompt_ms": 100, "predicted_n": 4, "predicted_ms": 400, "draft_n_accepted": guessed,
                },
            }
        )
        self.wfile.write(b"data: [DONE]\n\n")
        self.close_connection = True


def main() -> None:
    words = sys.argv[1:]
    if "--version" in words:
        log("version: b1 (fake)")
        return
    if "--list-devices" in words:
        print("Available devices:\n  Vulkan0: Stand-in Graphics (ADL GT2) (8192 MiB, 4096 MiB free)")
        return
    if "--help" in words:
        log(HELP)
        return
    for index, word in enumerate(words):
        if word.startswith("--"):
            follower = words[index + 1] if index + 1 < len(words) else ""
            ARGS[word] = "" if follower.startswith("--") else follower
    if not os.path.isfile(ARGS.get("--model", "")):
        log("error: no such model file")
        sys.exit(1)
    if ARGS.get("--load-mode") == "dio":
        log('error while handling argument "--load-mode": not possible on this disk')
        sys.exit(1)
    if ARGS.get("--verbosity") == "4":
        log("I common_memory_breakdown_print: | memory breakdown [MiB] | total free self model context compute unaccounted |")
        log("I x: |   - Vulkan0 (Intel(R) Iris(R) Xe Graphics (ADL GT2)) | 23434 = 21090 + (3102 =  2808 +     240 +      54) +        -758 |")
        log("I x: |   - Host                                             |                   181 =   167 +       0 +      14                |")
        log("I common_fit_params: successfully fit params to free device memory")
        time.sleep(30)
    server = ThreadingHTTPServer((ARGS["--host"], int(ARGS["--port"])), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def finish(*_args: object) -> None:
        if table := ARGS.get("--lookup-cache-dynamic"):
            with open(table, "ab") as file:
                file.write(b"x")
        if folder := ARGS.get("--cache-disk"):
            time.sleep(0.5 if "slow-save" in ARGS["--alias"] else 0)
            with open(os.path.join(folder, "written-at-the-end.bin"), "wb") as file:
                file.write(b"the chat")
        os._exit(0)

    signal.signal(signal.SIGTERM, finish)
    for step in range(1, 5):
        time.sleep(0.25 if "slow-load" in ARGS["--alias"] else 0.01)
        PROGRESS[0] = step / 4
        if step == 2 and "crash-on-load" in ARGS["--alias"]:
            log("ggml_vulkan: Device memory allocation of size 9000000000 failed: ErrorOutOfDeviceMemory")
            sys.exit(1)
    LOADED.set()
    log("server is listening")
    while True:
        time.sleep(60)


if __name__ == "__main__":
    main()
