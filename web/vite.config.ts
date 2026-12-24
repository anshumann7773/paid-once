import { defineConfig } from "vite";

export default defineConfig({
  base: "./",
  optimizeDeps: { exclude: ["@electric-sql/pglite"] },
  server: { fs: { allow: [".."] } },            // the page runs the ledger's own schema.sql
  build: { target: "es2022", chunkSizeWarningLimit: 1000 },
});
