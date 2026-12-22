import { useEffect, useRef, useState } from "react";
import type { Terminal as Xterm } from "@xterm/xterm";

/** Output of commands in the project, with a line to run your own. */
export function Terminal({
  output,
  onRun,
}: {
  output: string[];
  onRun: (command: string) => Promise<void>;
}) {
  const box = useRef<HTMLDivElement | null>(null);
  const term = useRef<Xterm | null>(null);
  const written = useRef(0);
  const latest = useRef(output);
  latest.current = output;
  const [plain, setPlain] = useState(false);
  const [command, setCommand] = useState("");
  const [running, setRunning] = useState(false);

  const writeNew = () => {
    if (latest.current.length < written.current) {
      term.current?.reset(); // another chat was opened
      written.current = 0;
    }
    for (; written.current < latest.current.length; written.current += 1) {
      term.current?.write(latest.current[written.current]);
    }
  };

  useEffect(() => {
    let gone = false;
    let stop = () => {};
    void (async () => {
      try {
        const [{ Terminal: XtermView }, { FitAddon }] = await Promise.all([
          import("@xterm/xterm"),
          import("@xterm/addon-fit"),
          import("@xterm/xterm/css/xterm.css"),
        ]);
        if (gone || !box.current) return;
        const view = new XtermView({
          fontFamily: "JetBrains Mono, Ubuntu Mono, monospace",
          fontSize: 12,
          convertEol: true,
          disableStdin: true,
          theme: { background: "#161614", foreground: "#eceae4", cursor: "#161614" },
        });
        const fit = new FitAddon();
        view.loadAddon(fit);
        view.open(box.current);
        const resize = new ResizeObserver(() => fit.fit());
        resize.observe(box.current);
        term.current = view;
        stop = () => {
          resize.disconnect();
          view.dispose();
        };
        writeNew();
      } catch {
        if (!gone) setPlain(true); // no canvas here: show the text itself
      }
    })();
    return () => {
      gone = true;
      stop();
      term.current = null;
      written.current = 0;
    };
  }, []);

  useEffect(() => {
    if (term.current) writeNew();
  }, [output]);

  return (
    <div className="terminal">
      {plain ? (
        <pre className="terminal-box">{output.join("")}</pre>
      ) : (
        <div ref={box} className="terminal-box" />
      )}
      <form
        className="field-row"
        onSubmit={(e) => {
          e.preventDefault();
          const line = command.trim();
          if (!line || running) return;
          setRunning(true);
          setCommand("");
          void onRun(line).finally(() => setRunning(false));
        }}
      >
        <input
          type="text"
          className="input-line mono"
          aria-label="Command"
          placeholder="Run a command in the project"
          value={command}
          onChange={(e) => setCommand(e.target.value)}
        />
        <button type="submit" className="btn primary" disabled={running || !command.trim()}>
          Run
        </button>
      </form>
    </div>
  );
}
