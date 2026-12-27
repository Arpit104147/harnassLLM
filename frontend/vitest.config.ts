import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  // A test compares the pictures with the skill that asks for them
  server: { fs: { allow: [".."] } },
  test: {
    environment: "jsdom",
    testTimeout: 20_000,
    // Style files are empty in tests unless they are named here
    css: { include: [/theme\.css/, /looks\.css/] },
    setupFiles: ["./src/__tests__/setup.ts"],
    include: ["src/__tests__/**/*.test.{ts,tsx}"],
  },
});
