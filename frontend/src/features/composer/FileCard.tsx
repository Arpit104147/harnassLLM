import type { ReactNode } from "react";
import { FileText } from "lucide-react";
import { fileSize } from "./fileFacts";

export type FileUse = "whole" | "parts";

const CHOICES: [FileUse, string][] = [
  ["parts", "Fitting pages"],
  ["whole", "Whole document"],
];

/** A file that waits to be sent, with its size and how the model gets it. */
export function FileCard({
  name,
  pages,
  tokens,
  problem,
  ocr,
  ocrPages,
  choice,
  children,
}: {
  name: string;
  pages: number;
  tokens: number;
  problem: string;
  ocr?: "" | "tesseract";
  ocrPages?: number;
  /** Left out where there is nothing to choose */
  choice?: { value: FileUse; fitsWhole: boolean; whyNot: string; onChange: (use: FileUse) => void };
  /** The button that removes the file */
  children?: ReactNode;
}) {
  return (
    <span className={`file-card ${problem ? "broken" : ""}`}>
      <span className="file-card-name">
        <FileText size={14} />
        <span title={name}>{name}</span>
        {ocr === "tesseract" && (
          <span
            className="file-ocr-badge"
            title={
              ocrPages
                ? `Read ${ocrPages} scanned page${ocrPages === 1 ? "" : "s"} offline with Tesseract OCR`
                : "Read offline with Tesseract OCR"
            }
          >
            OCR
          </span>
        )}
        {children}
      </span>
      {problem ? (
        <span className="file-card-problem" role="alert">
          {problem}
        </span>
      ) : (
        tokens > 0 && <span className="file-card-size">{fileSize(pages, tokens)}</span>
      )}
      {choice && !problem && (
        <span className="file-card-choice" role="group" aria-label={`How the model gets ${name}`}>
          {CHOICES.map(([use, label]) => (
            <button
              key={use}
              type="button"
              aria-pressed={choice.value === use}
              disabled={use === "whole" && !choice.fitsWhole}
              onClick={() => choice.onChange(use)}
            >
              {label}
            </button>
          ))}
        </span>
      )}
      {choice && !choice.fitsWhole && <span className="file-card-size">{choice.whyNot}</span>}
    </span>
  );
}
