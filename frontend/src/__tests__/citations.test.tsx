import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { CitationButtons } from "../features/research/citations";

it("copies the references and says so", async () => {
  const cite = vi.fn().mockResolvedValue("[1] A paper.");
  render(<CitationButtons cite={cite} />);
  const writeText = vi.fn().mockResolvedValue(undefined);
  Object.assign(navigator, { clipboard: { writeText } });
  fireEvent.click(screen.getByRole("button", { name: "Copy references" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Copied.");
  expect(cite).toHaveBeenCalledWith("text");
  expect(writeText).toHaveBeenCalledWith("[1] A paper.");
});
