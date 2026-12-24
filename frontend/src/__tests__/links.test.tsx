import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { openLinksOutside } from "../utils/links";

afterEach(() => delete window.__TAURI_INTERNALS__);

it("hands links to the user's browser, but only in the app's own window", async () => {
  openLinksOutside();
  render(
    <>
      <a href="https://example.com/page" target="_blank" rel="noreferrer">
        <b>A page</b>
      </a>
      <a href="#here">Here</a>
    </>,
  );
  const page = screen.getByText("A page");
  const invoke = vi.fn(async () => {});
  expect(fireEvent.click(page)).toBe(true); // a browser opens it itself
  window.__TAURI_INTERNALS__ = { invoke };
  expect(fireEvent.click(page)).toBe(false);
  await vi.waitFor(() => expect(invoke).toHaveBeenCalledTimes(1));
  expect(invoke.mock.calls[0]).toEqual(expect.arrayContaining(["open_link", { url: "https://example.com/page" }]));
  fireEvent.click(screen.getByText("Here"));
  await new Promise((done) => setTimeout(done, 20));
  expect(invoke).toHaveBeenCalledTimes(1);
});
