import { useEffect, useRef, useState } from "react";
import { Pencil } from "lucide-react";

/** Top-bar title that lets the user click to rename an active session inline. */
export function ChatTitle({
  title,
  editable,
  onRename,
}: {
  title: string;
  editable: boolean;
  onRename: (nextTitle: string) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState(title);
  const inputRef = useRef<HTMLInputElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    setEditing(false);
    setValue(title);
  }, [title]);

  useEffect(() => {
    if (editing) {
      inputRef.current?.focus();
      inputRef.current?.select();
    }
  }, [editing]);

  if (!editable) {
    return <h1 title={title}>{title}</h1>;
  }

  const commit = () => {
    const trimmed = value.trim();
    setEditing(false);
    if (trimmed && trimmed !== title) {
      onRename(trimmed);
    } else {
      setValue(title);
    }
  };

  const cancel = () => {
    setEditing(false);
    setValue(title);
    window.setTimeout(() => buttonRef.current?.focus(), 0);
  };

  if (editing) {
    return (
      <input
        ref={inputRef}
        type="text"
        className="topbar-title-input"
        aria-label="Chat title"
        value={value}
        maxLength={120}
        onChange={(e) => setValue(e.target.value)}
        onBlur={commit}
        onKeyDown={(e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            commit();
          } else if (e.key === "Escape") {
            e.preventDefault();
            cancel();
          }
        }}
      />
    );
  }

  return (
    <h1 title={title}>
      <button
        ref={buttonRef}
        type="button"
        className="topbar-title-btn"
        aria-label={`Rename chat: ${title}`}
        title="Click to rename"
        onClick={() => {
          setValue(title);
          setEditing(true);
        }}
      >
        <span className="topbar-title-text">{title}</span>
        <Pencil size={12} className="topbar-title-edit-icon" aria-hidden="true" />
      </button>
    </h1>
  );
}
