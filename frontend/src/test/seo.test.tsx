import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AppRoutes, appRoutes } from "@/app/router";
import { addTranslations, setLang } from "@/shared/i18n";
import { sq } from "@/shared/i18n/sq";
import lists from "@/shared/seo/lists.json";
import { PAGE_HEADS, sitePages } from "@/shared/seo/pages";

import indexHtml from "../../index.html?raw";

// The files the build writes for each address (vite.config.ts, ADR-045).
const SITE = "https://gjurme.example";
const files = sitePages(indexHtml, sq, lists, SITE);
const doc = (name: string, from = files) => new DOMParser().parseFromString(from[name]!, "text/html");
const head = (d: Document) => ({
  title: d.title,
  description: d.querySelector('meta[name="description"]')?.getAttribute("content"),
  ogTitle: d.querySelector('meta[property="og:title"]')?.getAttribute("content"),
  canonical: d.querySelector('link[rel="canonical"]')?.getAttribute("href"),
  ogUrl: d.querySelector('meta[property="og:url"]')?.getAttribute("content"),
  robots: d.querySelector('meta[name="robots"]')?.getAttribute("content"),
});

describe("a page's own HTML file", () => {
  it("exists for every static page of the router", () => {
    const paths = appRoutes.map((r) => r.path).filter((p) => p !== "/" && !/[:*]/.test(p));
    expect(Object.keys(PAGE_HEADS).sort()).toEqual(paths.sort());
  });

  describe("says what the page says once its scripts have run", () => {
    beforeEach(() => {
      vi.stubGlobal("fetch", vi.fn(() => new Promise(() => {})));
      document.head.innerHTML = "";
      addTranslations(sq);
      setLang("sq");
    });
    afterEach(() => {
      vi.unstubAllGlobals();
      setLang("en");
    });

    it.each(["/", ...Object.keys(PAGE_HEADS)])("%s", async (path) => {
      const file = head(doc(path === "/" ? "index.html" : `${path.slice(1)}.html`));
      render(
        <QueryClientProvider client={new QueryClient()}>
          <MemoryRouter initialEntries={[path]}><AppRoutes /></MemoryRouter>
        </QueryClientProvider>,
      );
      await waitFor(() => expect(document.title).toBe(file.title), { timeout: 5000 });
      const live = head(document);
      expect(live.description).toBe(file.description);
      expect(new URL(live.canonical!).pathname).toBe(new URL(file.canonical!).pathname);
      expect(file.ogUrl).toBe(file.canonical);
      if (path !== "/") expect(file.ogTitle).toBe(file.title); // the home page has a text for sharing
    });
  });

  it("gives every topic and outlet its name, and no two addresses the same title", () => {
    expect(head(doc("topics/economy.html"))).toMatchObject({ title: "Ekonomi & Biznes · GJURMË", canonical: `${SITE}/topics/economy`, robots: undefined });
    expect(head(doc("sources/koha.html"))).toMatchObject({
      title: "KOHA · GJURMË",
      description: "KOHA: vlerësimet, pronësia dhe mbulimi.",
      canonical: `${SITE}/sources/koha`,
    });
    const named = Object.keys(files).filter((f) => f !== "app.html");
    expect(named).toHaveLength(2 + Object.keys(PAGE_HEADS).length + lists.topics.length + lists.outlets.length);
    expect(new Set(named.map((f) => doc(f).title)).size).toBe(named.length);
  });

  it("is the whole app, whatever the address", () => {
    for (const name of Object.keys(files)) {
      const d = doc(name);
      expect(d.getElementById("root"), name).not.toBeNull();
      expect(d.querySelectorAll("title"), name).toHaveLength(1);
      expect(d.querySelectorAll('meta[name="description"]'), name).toHaveLength(1);
      expect([...d.querySelectorAll("script[src]")].map((s) => s.getAttribute("src")), name).toEqual(["/theme.js", "/src/app/main.tsx"]);
    }
  });
});

describe("addresses without a file of their own", () => {
  it("a story's file claims no address and no name: the scripts know them", () => {
    expect(files["app.html"]).toBe(indexHtml);
    expect(head(doc("app.html"))).toMatchObject({ canonical: undefined, ogUrl: undefined, robots: undefined });
  });

  it("the 404 page is not to be listed", () => {
    expect(head(doc("404.html"))).toMatchObject({ title: "Nuk u gjet · GJURMË", robots: "noindex", canonical: undefined });
  });
});

describe("the site's name for search engines", () => {
  const data = (d: Document) => d.querySelector('script[type="application/ld+json"]')?.textContent;

  it("is on the home page only", () => {
    expect(JSON.parse(data(doc("index.html"))!)).toMatchObject({ "@type": "WebSite", name: "GJURMË", url: `${SITE}/` });
    expect(data(doc("about.html"))).toBeUndefined();
  });

  it("claims no address when the build does not know it", () => {
    const local = sitePages(indexHtml, sq, lists, "");
    expect(local["index.html"]).toBe(indexHtml);
    expect(head(doc("about.html", local))).toMatchObject({ title: "Metodologjia · GJURMË", canonical: undefined });
  });
});

describe("sitePages", () => {
  it("keeps names as text", () => {
    const hostile = { topics: [], outlets: [{ slug: "x", name: `"><script>alert(1)</script>$&` }] };
    const page = sitePages(indexHtml, sq, hostile, SITE)["sources/x.html"]!;
    expect(page).not.toContain("<script>alert");
    expect(new DOMParser().parseFromString(page, "text/html").title).toBe(`"><script>alert(1)</script>$& · GJURMË`);
  });

  it("stops the build when index.html or the catalog has changed under it", () => {
    expect(() => sitePages(indexHtml.replace(/<title>.*<\/title>/, ""), sq, lists, SITE)).toThrow("index.html");
    expect(() => sitePages(indexHtml, {}, lists, SITE)).toThrow("sq.ts");
  });
});
