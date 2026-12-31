#!/usr/bin/env python3
"""A stand-in for a language server that speaks the protocol over its input and output, like real ones do.

It finds one kind of mistake: a line with `nothere` uses a name that is not defined, and `warnme` gives a warning.
Words after its name change what it does:
  "silent"     never answers the greeting
  "slow-hover" never answers a hover question
  "asks"       asks the app for its settings before it answers the greeting, and waits for that answer
  "no-hover"   says that it cannot answer hover questions
  "links"      answers definition questions in the newer form, with links
The file named by FAKE_LSP_LOG gets one line for each message that arrives.
"""

import json
import os
import sys

WORDS = set(sys.argv[1:])
LOG = os.environ.get("FAKE_LSP_LOG")
documents: dict[str, str] = {}


def log(text: str) -> None:
    if LOG:
        with open(LOG, "a", encoding="utf-8") as file:
            file.write(text + "\n")


def read() -> dict | None:
    length = -1
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            return None
        line = line.strip()
        if not line and length >= 0:
            break
        name, _, value = line.partition(b":")
        if name.lower() == b"content-length":
            length = int(value)
    return json.loads(sys.stdin.buffer.read(length))


def write(message: dict) -> None:
    body = json.dumps(message).encode("utf-8")
    sys.stdout.buffer.write(b"Content-Length: %d\r\n\r\n%s" % (len(body), body))
    sys.stdout.buffer.flush()


def answer(number: int, result: object) -> None:
    write({"jsonrpc": "2.0", "id": number, "result": result})


def publish(uri: str) -> None:
    found = []
    for number, line in enumerate(documents[uri].split("\n")):
        if (at := line.find("nothere")) >= 0:
            found.append({
                "range": {"start": {"line": number, "character": at}, "end": {"line": number, "character": at + 7}},
                "severity": 1, "message": '"nothere" is not defined', "source": "fake", "code": "undefined",
            })  # fmt: skip
        if (at := line.find("warnme")) >= 0:
            found.append({
                "range": {"start": {"line": number, "character": at}, "end": {"line": number, "character": at + 6}},
                "severity": 2, "message": "a warning", "source": "fake",
            })  # fmt: skip
    write({"jsonrpc": "2.0", "method": "textDocument/publishDiagnostics", "params": {"uri": uri, "diagnostics": found}})


def place(uri: str, line: int, character: int) -> dict:
    spot = {"line": line, "character": character}
    return {"uri": uri, "range": {"start": spot, "end": {"line": line, "character": character + 3}}}


def capabilities() -> dict:
    found = {
        "textDocumentSync": 1, "definitionProvider": True, "referencesProvider": True, "hoverProvider": True,
        "signatureHelpProvider": {"triggerCharacters": ["("]}, "documentSymbolProvider": True,
    }  # fmt: skip
    if "no-hover" in WORDS:
        del found["hoverProvider"]
    return found


def handle(message: dict) -> bool:
    """Do what a message asks. Returns False to end."""
    method, number, params = message.get("method"), message.get("id"), message.get("params") or {}
    log(str(method or f"answer {number}"))
    if method == "initialize":
        if "silent" in WORDS:
            return True
        if "asks" in WORDS:
            write({"jsonrpc": "2.0", "id": "ask-1", "method": "workspace/configuration", "params": {"items": [{"section": "python"}]}})
            reply = read()
            log(f"settings {json.dumps(reply)}")
        answer(number, {"capabilities": capabilities(), "serverInfo": {"name": "fake"}})
    elif method == "shutdown":
        answer(number, None)
    elif method == "exit":
        return False
    elif method == "textDocument/didOpen":
        documents[params["textDocument"]["uri"]] = params["textDocument"]["text"]
        publish(params["textDocument"]["uri"])
    elif method == "textDocument/didChange":
        documents[params["textDocument"]["uri"]] = params["contentChanges"][-1]["text"]
        publish(params["textDocument"]["uri"])
    elif method == "textDocument/definition":
        uri = params["textDocument"]["uri"]
        if "links" in WORDS:
            spot = place(uri, 0, 4)["range"]
            answer(number, [{"targetUri": uri, "targetRange": spot, "targetSelectionRange": spot}])
        else:
            answer(number, place(uri, 0, 4))
    elif method == "textDocument/references":
        uri = params["textDocument"]["uri"]
        answer(number, [place(uri, 0, 4), place(uri, 5, 6)])
    elif method == "textDocument/hover":
        if "slow-hover" in WORDS:
            return True
        spot = params["position"]
        answer(number, {"contents": {"kind": "plaintext", "value": f"at {spot['line']}:{spot['character']}"}})
    elif method == "textDocument/signatureHelp":
        answer(number, {"signatures": [{"label": "add(a, b)", "documentation": "Adds."}], "activeSignature": 0})
    elif method == "textDocument/documentSymbol":
        whole = {"start": {"line": 0, "character": 0}, "end": {"line": 2, "character": 0}}
        inner = {"start": {"line": 1, "character": 4}, "end": {"line": 1, "character": 9}}
        answer(number, [{
            "name": "add", "kind": 12, "range": whole, "selectionRange": whole,
            "children": [{"name": "total", "kind": 13, "range": inner, "selectionRange": inner}],
        }])  # fmt: skip
    elif number is not None:
        write({"jsonrpc": "2.0", "id": number, "error": {"code": -32601, "message": "unknown"}})
    return True


def main() -> None:
    print("fake language server starts", file=sys.stderr, flush=True)
    while (message := read()) is not None:
        if not handle(message):
            return


if __name__ == "__main__":
    main()
