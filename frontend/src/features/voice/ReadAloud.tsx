import { createContext, useContext } from "react";
import { Square, Volume2 } from "lucide-react";

export interface Reader {
  /** Which answer is being read out. */
  reading: string | null;
  read: (id: string, text: string) => void;
  quiet: () => void;
}

export const ReaderContext = createContext<Reader | null>(null);

/** Read an answer out, or stop reading it. */
export function ReadAloud({ id, text }: { id: string; text: string }) {
  const reader = useContext(ReaderContext);
  if (!reader) return null;
  const mine = reader.reading === id;
  const label = mine ? "Stop reading" : "Read aloud";
  return (
    <button
      type="button"
      className="ghost-btn"
      aria-label={label}
      title={label}
      onClick={() => (mine ? reader.quiet() : reader.read(id, text))}
    >
      {mine ? <Square size={13} /> : <Volume2 size={14} />}
    </button>
  );
}
