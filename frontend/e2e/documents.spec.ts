import { execFileSync } from "node:child_process";
import { resolve } from "node:path";
import { expect, test } from "@playwright/test";

/** The 30 page handbook of the tests, or a scan of one page */
function pdf(code: string): Buffer {
  const root = resolve(process.cwd(), "..");
  const program = `import sys; from tests.fakes.pdf import make_pdf, handbook; sys.stdout.buffer.write(${code})`;
  return execFileSync("../.venv/bin/python", ["-c", program], {
    cwd: process.cwd(),
    env: { ...process.env, PYTHONPATH: root },
  });
}

test("a long PDF: its size, the choice, the answer with its pages, also after a reload", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("tab", { name: "Chat" }).click();
  await page.getByRole("button", { name: "New chat" }).first().click();
  const picker = page.getByLabel("Add files");
  await picker.setInputFiles({ name: "scan.pdf", mimeType: "application/pdf", buffer: pdf("make_pdf(['x'], scanned=True)") });
  await expect(page.getByRole("alert")).toContainText("Install Tesseract to read it offline");
  await page.getByRole("button", { name: "Remove scan.pdf" }).click();

  await picker.setInputFiles({ name: "handbook.pdf", mimeType: "application/pdf", buffer: pdf("make_pdf(handbook())") });
  await expect(page.getByText(/^30 pages, about [\d,]+ tokens$/)).toBeVisible();
  await expect(page.getByRole("button", { name: "Fitting pages" })).toHaveAttribute("aria-pressed", "true");
  const box = page.getByRole("textbox", { name: "Message", exact: true });
  await box.fill("what is the gate code?");
  await box.press("Enter");

  const line = page.getByRole("button", { name: /^From handbook\.pdf, pages? .*4/ });
  await expect(line).toBeVisible();
  await line.press("Enter");
  await expect(page.locator(".source-passage").filter({ hasText: "4719" })).toBeVisible();

  await page.reload();
  await expect(page.getByText(/30 pages, about .* · fitting pages/)).toBeVisible();
  await line.click();
  await expect(page.locator(".source-passage").filter({ hasText: "4719" })).toBeVisible();
});
