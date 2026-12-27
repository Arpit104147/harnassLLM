import { type ReactNode, useEffect, useState } from "react";

/** A picture that waits to be sent, as a small picture of itself. */
export function PictureChip({ file, children }: { file: File; children: ReactNode }) {
  const [address, setAddress] = useState("");
  useEffect(() => {
    const made = URL.createObjectURL(file);
    setAddress(made);
    return () => URL.revokeObjectURL(made);
  }, [file]);
  return (
    <span className="picture-chip" title={file.name}>
      {address && <img src={address} alt={file.name} />}
      {children}
    </span>
  );
}
