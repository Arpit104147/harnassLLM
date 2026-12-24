import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";

/** Vite's own link lacks the password, so the page it opens cannot start */
const linkOfTheServer: Plugin = {
  name: "harnass-link",
  configureServer(server) {
    server.printUrls = () =>
      server.config.logger.info(
        "\n  Open the link that `harnassllm serve` printed in its terminal, not " +
          "the plain address: it has the password.\n",
      );
  },
};

export default defineConfig({
  plugins: [react(), linkOfTheServer],
  clearScreen: false,
  build: {
    // A font inside a style file is a `data:` address, which the window's policy does not allow
    assetsInlineLimit: (file) => (/\.(woff2?|ttf)$/.test(file) ? false : undefined),
  },
  server: {
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
  },
});
