// The pictures of the README, taken from the demo backend: `npm run pictures`.
import { defineConfig } from "@playwright/test";
import base from "./playwright.config";

export default defineConfig({
  ...base,
  testMatch: "pictures.ts",
  workers: 1,
  fullyParallel: false,
  use: { ...base.use, viewport: { width: 1360, height: 850 }, colorScheme: "light" },
});
