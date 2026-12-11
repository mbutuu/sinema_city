import path from "node:path";
import { defineConfig, devices } from "@playwright/test";

// Runs against a production build on :3131 (so dev overlays and dev-only slowness don't skew results)
// and the API on :8100 with the mock payment provider. Both are reused if already running.
const API = path.resolve(__dirname, "..", "api");
export default defineConfig({
  testDir: "e2e",
  timeout: 60_000,
  expect: { timeout: 10_000 },
  fullyParallel: false,
  workers: 1,
  reporter: [["list"]],
  use: { baseURL: "http://localhost:3131", trace: "retain-on-failure" },
  projects: [
    {
      name: "cheap-android",
      use: { ...devices["Galaxy S8"], viewport: { width: 360, height: 740 }, deviceScaleFactor: 2 },
    },
  ],
  webServer: [
    { command: `${API}/.venv/bin/uvicorn app.main:app --port 8100 --app-dir ${API}`, port: 8100, reuseExistingServer: true },
    { command: "npm run build && npx next start -p 3131", port: 3131, reuseExistingServer: true, timeout: 240_000 },
  ],
});
