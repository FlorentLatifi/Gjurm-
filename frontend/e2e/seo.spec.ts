/// <reference lib="dom" />
/// <reference lib="dom.iterable" />
import { expect, test } from "./fixtures";

// What search engines and link previews get, through the edge (Caddyfile; vercel.json has the
// same rules, backend/tests/unit/test_free_hosting.py). ADR-025, ADR-045.
const GOOGLEBOT = "Mozilla/5.0 (Linux; Android 6.0.1; Nexus 5X) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/139.0 Mobile Safari/537.36 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)";
const VIBERS_BROWSER = "Mozilla/5.0 (Linux; Android 14; SM-A536B; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/139.0.7258.158 Mobile Safari/537.36 Viber/26.1.2.0";

type Request = import("@playwright/test").APIRequestContext;
async function stories(request: Request, n: number): Promise<number[]> {
  const list = await (await request.get(`/api/v1/stories?days=30&min_sources=2&page_size=${n}`)).json();
  return (list.items as { id: number }[]).map((s) => s.id);
}
const titleOf = (html: string) => /<title>(.*?)<\/title>/.exec(html)?.[1]?.replace(/&amp;/g, "&");

test.describe("before any script runs", () => {
  test.use({ albanian: true });

  for (const path of ["/", "/about", "/topics", "/sources", "/topics/economy", "/sources/koha"]) {
    test(`${path} has the title it keeps`, async ({ page, request }) => {
      const answer = await request.get(path);
      expect(answer.status()).toBe(200);
      const title = titleOf(await answer.text());
      expect(title).toContain("GJURMË");
      await page.goto(path);
      await expect(page.getByRole("heading", { level: 1 }).first()).toBeAttached();
      await page.waitForLoadState("networkidle");
      await expect(page).toHaveTitle(title!);
    });
  }

  test("an address that does not exist is a 404, and still the site", async ({ page, request }) => {
    for (const path of ["/nuk-ekziston", "/about/x", "/wp-login.php", "/topics/nuk-ka", "/sources/nuk-ka", "/stories/abc", "/stories/0"]) {
      const answer = await request.get(path);
      expect(answer.status(), path).toBe(404);
      expect(await answer.text(), path).toContain('<meta name="robots" content="noindex"');
      expect(answer.headers()["content-security-policy"], path).toContain("default-src 'self'");
    }
    await page.goto("/nuk-ekziston");
    await expect(page.getByRole("heading", { level: 1 })).toHaveText("Faqja nuk u gjet");
    await expect(page.getByRole("navigation").first()).toBeVisible();
  });

  test("a page has one address, and a redirect never leaves the site", async ({ baseURL, request }) => {
    const go = async (path: string) => {
      const r = await request.get(baseURL + path, { maxRedirects: 0 });
      return [r.status(), r.headers()["location"]];
    };
    expect(await go("/about/?a=1")).toEqual([308, "/about?a=1"]);
    expect(await go("/topics/kosovo_serbia/")).toEqual([308, "/topics/kosovo_serbia"]);
    for (const path of ["//evil/", "///evil/", "//evil.example/", "/%5Cevil/", "/%2Fevil/", "/https://evil.example/"]) {
      const [, location] = await go(path);
      expect(location ?? "/", path).toMatch(/^\/(?![/\\])/);
    }
  });
});

test.describe("a story", () => {
  test.use({ albanian: true });

  test("says the same to a search engine as to a reader", async ({ page, request }) => {
    const ids = await stories(request, 4);
    expect(ids.length).toBeGreaterThan(1);
    for (const id of ids) {
      const answer = await request.get(`/stories/${id}`, { headers: { "User-Agent": GOOGLEBOT } });
      expect(answer.status()).toBe(200);
      const html = await answer.text();
      expect(html).not.toContain('id="root"');
      const crawled = await page.evaluate((source) => {
        const d = new DOMParser().parseFromString(source, "text/html");
        const text = (s: string) => [...d.querySelectorAll(s)].map((e) => e.textContent!.replace(/\s+/g, " ").trim());
        const canonical = d.querySelector('link[rel="canonical"]')!.getAttribute("href")!;
        const site = canonical.replace(/\/stories\/\d+$/, "");
        const links = [...d.querySelectorAll("article a")].map((a) => a.getAttribute("href")!.replace(site, ""));
        return { title: d.title, canonical, links, texts: text("h1, h2, article p > span, article a").filter(Boolean) };
      }, html);

      await page.goto(`/stories/${id}`);
      const story = page.locator(".story-page");
      await expect(story).toBeVisible();
      await expect(page).toHaveTitle(crawled.title);
      expect(crawled.canonical).toMatch(new RegExp(`/stories/${id}$`));
      const shown = (await story.innerText()).replace(/\s+/g, " ").toLowerCase();
      const hrefs = await story.locator("a").evaluateAll((as) => as.map((a) => a.getAttribute("href")));
      // nothing a reader does not see ...
      expect(crawled.texts.filter((t) => !shown.includes(t.toLowerCase()))).toEqual([]);
      expect(crawled.links.filter((l) => !hrefs.includes(l))).toEqual([]);
      // ... and no outlet's report left out
      const reports = await page.locator(".story-compare a[href^='http']").evaluateAll((as) => as.map((a) => a.getAttribute("href")!));
      expect(reports.length).toBeGreaterThan(1);
      expect(reports.filter((r) => !crawled.links.includes(r))).toEqual([]);
    }
  });

  test("that does not exist is a 404 for a search engine", async ({ request }) => {
    const answer = await request.get("/stories/999999999", { headers: { "User-Agent": GOOGLEBOT } });
    expect(answer.status()).toBe(404);
  });

  test("opens in Viber's own browser", async ({ browser, baseURL, request }) => {
    const [id] = await stories(request, 1);
    const context = await browser.newContext({ baseURL, userAgent: VIBERS_BROWSER });
    const page = await context.newPage();
    let loads = 0;
    page.on("request", (r) => (loads += Number(r.isNavigationRequest())));
    await page.goto(`/stories/${id}`);
    await expect(page.locator(".story-page")).toBeVisible();
    expect(loads).toBe(1);
    await context.close();
    // its link preview is another program, with the same name
    const preview = await request.get(`/stories/${id}`, { headers: { "User-Agent": "Viber/22.4.0" } });
    expect(await preview.text()).toContain('property="og:title"');
    expect(await preview.text()).not.toContain('id="root"');
  });
});
