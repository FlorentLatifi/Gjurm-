/**
 * The HTML files the build writes besides index.html (vite.config.ts, ADR-045). A single-page
 * app answers every address with one file, so before its scripts run every page has the home
 * page's title and an address that does not exist looks like one that does. Search engines read
 * that first, and some read nothing else.
 *
 * - One file per page, topic and outlet, with the head that useTitle gives it in the browser.
 * - app.html for single stories, articles and names, which only the database knows.
 * - 404.html for every other address: the edge sends it with status 404.
 *
 * vercel.json and the Caddyfile choose the file. Each file is the whole app: the reader sees no
 * difference, and nothing is fetched from the API before the page's own code asks for it.
 */
interface Head {
  title: string;
  description: string;
}

/** The router's static pages with the texts their components give useTitle (seo.test.tsx). */
export const PAGE_HEADS: Record<string, Head> = {
  "/blindspot": { title: "Blindspot", description: "Stories one side of the spectrum, or one country's media, barely covered." },
  "/my-news": { title: "My news bias", description: "The balance of the outlets you read, kept only in your browser." },
  "/dashboard": { title: "Dashboard", description: "What Albanian and Balkan media are reporting right now: topics, people, tone." },
  "/trends": { title: "Trends", description: "Accelerating topics, people suddenly in the news and shifts in tone." },
  "/topics": { title: "Topics", description: "Which topics dominate Albanian-language news, and how each is trending." },
  "/entities": { title: "People & organisations", description: "Who and what is most discussed in Albanian-language news." },
  "/sources": { title: "Sources", description: "How Albanian-language outlets differ in volume, topics and tone." },
  "/articles": { title: "Articles", description: "Search Albanian-language news by keyword, topic, outlet, tone and date." },
  "/about": { title: "Methodology", description: "How GJURMË collects, analyses and presents news data, and its limitations." },
  "/who-we-are": { title: "Who we are", description: "Who runs GJURMË, how it is funded, how outlets can reply and how corrections work." },
  "/privacy": { title: "Privacy", description: "What GJURMË keeps about its readers: on the server, in your browser, and at its providers." },
  "/status": { title: "Status", description: "Pipeline freshness and source health." },
};

export interface SiteLists {
  topics: { slug: string; name: string; description: string }[];
  outlets: { slug: string; name: string }[];
}

const escape = (s: string) => s.replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

/** `html` with `pattern` replaced; the build fails when index.html no longer has it. */
function replaced(html: string, pattern: RegExp, by: string): string {
  if (!pattern.test(html)) throw new Error(`index.html: ${pattern} not found`);
  return html.replace(pattern, () => by);
}

function withHead(html: string, { title, description }: Head): string {
  const meta = (attr: string, key: string, content: string) => {
    html = replaced(html, new RegExp(`<meta\\s+${attr}="${key}"[^>]*>`), `<meta ${attr}="${key}" content="${escape(content)}" />`);
  };
  html = replaced(html, /<title>[^<]*<\/title>/, `<title>${escape(title)}</title>`);
  meta("name", "description", description);
  meta("property", "og:title", title);
  meta("property", "og:description", description);
  return html;
}

const inHead = (html: string, ...tags: string[]) => replaced(html, /<\/head>/, `${tags.map((t) => `  ${t}\n`).join("")}  </head>`);

/** File name → HTML. `base` is the site's address, or "" when the build does not know it. */
export function sitePages(index: string, sq: Record<string, string>, lists: SiteLists, base: string): Record<string, string> {
  const t = (text: string) => {
    if (!(text in sq)) throw new Error(`sq.ts has no "${text}"`);
    return sq[text]!;
  };
  const named = (path: string, html: string) =>
    base ? inHead(html, `<link rel="canonical" href="${escape(base + path)}" />`, `<meta property="og:url" content="${escape(base + path)}" />`) : html;
  const page = (path: string, title: string, description: string) =>
    named(path, withHead(index, { title: `${title} · GJURMË`, description }));

  const files: Record<string, string> = { "app.html": index };
  // The name search engines show above the address (schema.org/WebSite). Data, not a script:
  // the Content-Security-Policy has nothing to say about it.
  const site = { "@context": "https://schema.org", "@type": "WebSite", name: "GJURMË", alternateName: "Gjurmë", url: `${base}/`, inLanguage: "sq" };
  files["index.html"] = base
    ? inHead(named("/", index), `<script type="application/ld+json">${JSON.stringify(site)}</script>`)
    : index;
  for (const [path, head] of Object.entries(PAGE_HEADS)) {
    files[`${path.slice(1)}.html`] = page(path, t(head.title), t(head.description));
  }
  for (const { slug, name, description } of lists.topics) {
    files[`topics/${slug}.html`] = page(`/topics/${slug}`, name, description);
  }
  for (const { slug, name } of lists.outlets) {
    const description = t("{outlet}: ratings, ownership and coverage.").replace("{outlet}", () => name);
    files[`sources/${slug}.html`] = page(`/sources/${slug}`, name, description);
  }
  files["404.html"] = inHead(
    withHead(index, { title: `${t("Not found")} · GJURMË`, description: t(SITE_DESCRIPTION) }),
    `<meta name="robots" content="noindex" />`,
  );
  return files;
}

const SITE_DESCRIPTION =
  "Albanian-language news grouped into stories: which outlets covered each one, by perspective, region and ownership, who reported first, and what one side missed — always linking to the original articles.";
