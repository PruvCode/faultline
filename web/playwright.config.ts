import { defineConfig, devices } from "@playwright/test";

const PORT = 4477;

export default defineConfig({
  testDir: "tests",
  outputDir: "test-results/output",
  fullyParallel: true,
  workers: 4,
  forbidOnly: !!process.env.CI,
  reporter: process.env.CI ? [["list"], ["html", { open: "never" }]] : "list",
  use: { baseURL: `http://127.0.0.1:${PORT}`, screenshot: "only-on-failure" },
  projects: [
    { name: "desktop", use: { ...devices["Desktop Chrome"], viewport: { width: 1360, height: 860 } } },
    { name: "mobile", use: { ...devices["Pixel 7"] } },
  ],
  // Tests run against the built dashboard served by the real server: run scripts/build_web.sh first.
  webServer: {
    command: "uv run --project .. python tests/seed.py",
    url: `http://127.0.0.1:${PORT}/api/health`,
    env: { PORT: `${PORT}` },
    timeout: 90_000,
    reuseExistingServer: false,
  },
});
