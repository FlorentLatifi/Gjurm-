import { readFileSync } from "node:fs";
import { fileURLToPath, URL } from "node:url";

import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv, type Plugin } from "vite";

import { interfaceStrings, parseCatalog } from "./src/shared/i18n/extract.ts";
import lists from "./src/shared/seo/lists.json" with { type: "json" };
import { sitePages } from "./src/shared/seo/pages.ts";

/**
 * The robots.txt rules. The site is a single-page app: a page's content comes from the public
 * API, so a search engine that renders the page (Googlebot, Bingbot) must be allowed to fetch
 * /api/v1/ or every story renders empty for it. The API's own answers carry
 * `X-Robots-Tag: noindex` (backend/src/gjurme/api/app.py), so the JSON is fetched but never
 * listed. The admin API, the API docs and the share pages stay closed: in robots.txt the
 * longest matching rule wins.
 */
export const ROBOTS_RULES = ["User-agent: *", "Allow: /", "Allow: /api/v1/", "Disallow: /api/v1/admin", "Disallow: /api/"];

const albanian = () => parseCatalog(readFileSync(fileURLToPath(new URL("./src/shared/i18n/sq.ts", import.meta.url)), "utf8"));

/**
 * Emits robots.txt, an HTML file for every address known at build time (shared/seo/pages.ts) and,
 * when the deployment URL is known too (VITE_PUBLIC_URL), the absolute og:image. The sitemap is
 * built by the API from the data (the edge routes /sitemap.xml there).
 */
function seoFiles(publicUrl: string | undefined): Plugin {
  const base = /^https?:\/\//.test(publicUrl ?? "") ? publicUrl!.replace(/\/$/, "") : "";
  return {
    name: "gjurme-seo-files",
    apply: "build",
    transformIndexHtml() {
      if (!base) return [];
      return [{ tag: "meta", attrs: { property: "og:image", content: `${base}/og-image.png` }, injectTo: "head" }];
    },
    generateBundle: {
      order: "post", // once index.html has its scripts and styles
      handler(_, bundle) {
        const robots = [...ROBOTS_RULES];
        if (base) robots.push(`Sitemap: ${base}/sitemap.xml`);
        this.emitFile({ type: "asset", fileName: "robots.txt", source: robots.join("\n") + "\n" });

        const index = bundle["index.html"];
        if (index?.type !== "asset") this.error("index.html is not in the bundle");
        const { "index.html": home, ...others } = sitePages(String(index.source), albanian(), lists, base);
        index.source = home!;
        for (const [fileName, source] of Object.entries(others)) this.emitFile({ type: "asset", fileName, source });
      },
    },
  };
}

/**
 * Vercel Web Analytics (cookieless, no personal data). The script is served by Vercel itself from
 * the same origin, so it exists only in a Vercel deploy (VERCEL=1 during its build): not in dev,
 * not in the Docker/Caddy build, not in CI or the e2e build. The script also counts the route
 * changes the SPA makes with the History API. Same origin, so the CSP (script-src/connect-src
 * 'self') needs no change.
 */
function vercelAnalytics(): Plugin {
  return {
    name: "gjurme-vercel-analytics",
    apply: "build",
    transformIndexHtml() {
      if (!process.env.VERCEL) return [];
      return [{ tag: "script", attrs: { defer: true, src: "/_vercel/insights/script.js" }, injectTo: "head" }];
    },
  };
}

/**
 * Microsoft Clarity's project (heatmaps and recordings, cookieless; src/app/clarity.ts, ADR-036).
 * Set for the production deploy on Vercel only: not in dev, CI, the e2e build, preview deploys or
 * the Docker/Caddy image. A VITE_CLARITY_ID set in Vercel overrides it; set it empty to turn
 * Clarity off. The CSP in vercel.json and the Caddyfile allows its hosts.
 */
const CLARITY_PROJECT = "zga1xwudy1";

function clarityProject(): void {
  if (process.env.VITE_CLARITY_ID === undefined && process.env.VERCEL_ENV === "production") {
    process.env.VITE_CLARITY_ID = CLARITY_PROJECT;
  }
}

/**
 * Gives every module the Albanian of the interface strings it uses (src/shared/i18n): one
 * catalog for translators, while each code chunk carries only its own text. The registration is
 * appended, so no code moves (map: null keeps the source map).
 */
function translations(): Plugin {
  const file = fileURLToPath(new URL("./src/shared/i18n/sq.ts", import.meta.url));
  let catalog = albanian();
  return {
    name: "gjurme-translations",
    enforce: "pre",
    transform(code, id) {
      const path = id.split("?")[0]!;
      if (!/\/src\/.*\.tsx?$/.test(path) || path.includes("/node_modules/") || path.includes("/src/shared/i18n/")) {
        return null;
      }
      const used = interfaceStrings(code).filter((s) => s in catalog);
      if (!used.length) return null;
      const entries = JSON.stringify(Object.fromEntries(used.map((s) => [s, catalog[s]])));
      const register = `\nimport { addTranslations as __addTranslations } from "@/shared/i18n";\n__addTranslations(${entries});\n`;
      return { code: code + register, map: null };
    },
    handleHotUpdate({ file: changed, server }) {
      if (changed !== file) return;
      catalog = albanian();
      server.moduleGraph.invalidateAll();
      server.ws.send({ type: "full-reload" });
      return [];
    },
  };
}

/**
 * On Vercel, a production build knows its address without configuration: the production domain
 * (the custom one once added, else <project>.vercel.app). Set before Vite reads the environment,
 * so the app's canonical and shared links (shared/lib/publicUrl) get it too.
 */
function vercelPublicUrl(): void {
  const host = process.env.VERCEL_PROJECT_PRODUCTION_URL;
  if (!process.env.VITE_PUBLIC_URL && process.env.VERCEL_ENV === "production" && host) {
    process.env.VITE_PUBLIC_URL = `https://${host}`;
  }
}

export default defineConfig(({ mode }) => {
  vercelPublicUrl();
  clarityProject();
  const env = loadEnv(mode, process.cwd(), "VITE_");
  return {
    plugins: [translations(), react(), seoFiles(env.VITE_PUBLIC_URL), vercelAnalytics()],
    resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) } },
    server: {
      port: 5173,
      proxy: { "/api": "http://127.0.0.1:8000", "/health": "http://127.0.0.1:8000" },
    },
    preview: { port: 4173, proxy: { "/api": "http://127.0.0.1:8000" } },
    build: {
      sourcemap: true,
      manifest: true,
      target: "es2022",
      rollupOptions: {
        output: {
          manualChunks: (id) => {
            // on every page: kept in one file, or a page that needs only part of it (the outage
            // notice) splits it, and every reader pays for the extra file
            if (/\/src\/shared\/(i18n|api|query)\//.test(id)) return "shared";
            if (id.includes("node_modules/recharts") || id.includes("node_modules/d3-")) return "recharts";
            // exact package names: react-redux and use-sync-external-store belong to Recharts
            if (/node_modules\/(react|react-dom|react-router|react-router-dom|scheduler)\//.test(id)) return "react";
            return undefined;
          },
        },
      },
    },
    test: {
      environment: "jsdom",
      globals: true,
      setupFiles: ["./src/test/setup.ts"],
      include: ["src/**/*.test.{ts,tsx}"],
      coverage: {
        provider: "v8",
        reporter: ["text", "lcov"],
        include: ["src/**"],
        exclude: ["src/shared/api/schema.gen.ts", "src/shared/api/contract.check.ts"],
      },
    },
  };
});
