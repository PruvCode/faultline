import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

const PAGES = [
  "/", "/traces", "/traces/candidate", "/traces/candidate/graph", "/compare", "/compare/baseline/candidate", "/failures",
  "/failures/candidate", "/replay?trace=candidate", "/datasets", "/experiments", "/tests", "/settings",
];

function problems(page: Page): string[] {
  const found: string[] = [];
  page.on("console", (m) => { if (m.type() === "error") found.push(m.text()); });
  page.on("pageerror", (e) => found.push(String(e)));
  page.on("request", (r) => { if (!r.url().startsWith("http://127.0.0.1:") && !r.url().startsWith("data:")) found.push(`outside request: ${r.url()}`); });
  return found;
}

const settled = async (page: Page) => {
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
  await page.waitForLoadState("networkidle");
};

for (const path of PAGES) {
  test(`${path} is clean, fits the screen and is accessible`, async ({ page }) => {
    const found = problems(page);
    for (const theme of ["light", "dark"] as const) {
      await page.emulateMedia({ colorScheme: theme, reducedMotion: "reduce" });
      await page.goto(path);
      await settled(page);
      expect(await page.evaluate(() => document.documentElement.scrollWidth - Math.round(document.body.getBoundingClientRect().width))).toBe(0);
      const { violations } = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
      expect(violations.map((v) => `${theme} ${v.id}: ${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | ")}`)).toEqual([]);
    }
    expect(found).toEqual([]);
  });
}

test("from overview to the step that went wrong", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("link", { name: "check_refund_eligibility was not called" }).first().click();
  await expect(page.getByRole("heading", { level: 1 })).toContainText("The candidate failed");
  await expect(page.getByText("First meaningful divergence").first()).toBeVisible();
  await expect(page.getByText("Not executed in the candidate").first()).toBeVisible();
});

test("comparison evidence can be opened and the report saved", async ({ page }) => {
  await page.goto("/compare/baseline/candidate");
  await page.getByRole("button", { name: "See evidence" }).click();
  await expect(page.getByText("No earlier recorded step explains this difference.").first()).toBeVisible();
  if (await page.getByRole("dialog").isVisible()) await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "Save report" }).click();
  await expect(page.getByText(/^Saved /)).toBeVisible();
});

test("a failure shows its saved comparison, by label too", async ({ page }) => {
  await page.goto("/failures/candidate");
  await expect(page.getByText("issue_refund ran without check_refund_eligibility")).toBeVisible();
  await expect(page.getByText("No comparison saved for this run")).toHaveCount(0);
});

test("traces can be searched and a step inspected", async ({ page }) => {
  await page.goto("/traces");
  await page.getByPlaceholder("Search name, label or id").fill("candidate");
  await expect(page.locator("tbody tr")).toHaveCount(1);
  await page.locator("tbody tr a").first().click();
  await page.getByText("issue_refund", { exact: true }).first().click();
  await expect(page.getByText("ORD-1042").first()).toBeVisible();
});

test("counterfactual replay runs from the browser", async ({ page }) => {
  await page.goto("/replay?trace=candidate&mode=fixture");
  await page.getByRole("button", { name: "Replay run" }).click();
  await expect(page.getByText(/identical/i).first()).toBeVisible();
});

test("text from a trace is never run", async ({ page }) => {
  await page.goto("/traces");
  await page.getByText("<b>hostile</b>").first().click();
  await settled(page);
  for (const name of ["lookup", "broken"]) {
    await page.getByText(name, { exact: true }).first().click();
    await expect(page.getByText(/window\.pwned/).first()).toBeVisible();
    await page.keyboard.press("Escape");
  }
  expect(await page.evaluate(() => (window as unknown as { pwned?: number }).pwned)).toBeUndefined();
  expect(await page.locator('a[href^="javascript:"], main img, main script').count()).toBe(0);
});

test("a trace of 1,500 steps stays light", async ({ page }) => {
  await page.goto("/traces/long");
  await expect(page.getByText("1,500 steps")).toBeVisible();
  expect(await page.locator("*").count()).toBeLessThan(5000);
});

test("unknown addresses and traces explain themselves", async ({ page }) => {
  await page.goto("/nowhere");
  await expect(page.getByRole("heading", { name: "Page not found" })).toBeVisible();
  await page.goto("/traces/doesnotexist");
  await expect(page.getByText(/No trace matches/)).toBeVisible();
});

test("the server going away is reported", async ({ page }) => {
  await page.route("**/api/traces?*", (r) => r.abort());
  await page.goto("/traces");
  await expect(page.getByText(/Cannot reach the FAULTLINE server/)).toBeVisible();
});

test("keyboard: command palette and theme", async ({ page, isMobile }) => {
  test.skip(isMobile, "needs a keyboard");
  await page.goto("/");
  await settled(page);
  await page.keyboard.press("ControlOrMeta+k");
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.keyboard.type("exper");
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/experiments/);
  await page.getByRole("button", { name: "Dark theme" }).click();
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
});
