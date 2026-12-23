import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";

import MyNewsPage from "@/features/reading/pages/MyNews";
import BlindspotPage from "@/features/stories/pages/Blindspot";
import { StoryPage } from "@/features/stories/pages/Story";
import type { BiasGroup, Blindspot, Blindspots, StoryArticle, StoryDetail } from "@/shared/api/types";
import { usePreferences } from "@/stores/preferences";
import { useReadingStore } from "@/stores/reading";

/**
 * ADR-040: a page says "blindspot" only where the API found one, and otherwise says what it
 * knows. The numbers are the live site's in December 2026: 2 outlets lean left, 1 leans right.
 */
const LIVE: Record<BiasGroup, number> = { left: 2, center: 18, right: 1, unrated: 0 };
const EVEN: Record<BiasGroup, number> = { left: 3, center: 9, right: 3, unrated: 0 };

const article: StoryArticle = {
  id: 1, title: "Kuvendi miraton buxhetin", url: "https://koha.example/1", published_at: "2026-12-16T08:00:00Z",
  language: "sq", summary_en: null, summary_sq: null, image_url: null, sentiment_label: "neutral", source_slug: "koha",
  source_name: "KOHA", source_country: "XK", source_bias: "center", source_factuality: "high",
  source_ownership: "private", is_first: true,
};
const story = (followed: Record<BiasGroup, number>, blindspots: Blindspot[] = []): StoryDetail => ({
  id: 7, title: article.title, url: article.url, language: "sq", summary_en: null, summary_sq: null,
  summary_scope: null, summary_outlets: null, image_url: null, source_slug: "koha", source_name: "KOHA",
  first_published_at: article.published_at, last_published_at: article.published_at, article_count: 1, source_count: 1,
  topic_slug: null, topic_name: null, topic_name_sq: null, first_source_slug: "koha", first_source_name: "KOHA",
  coverage: {
    bias: { left: 0, center: 1, right: 0, unrated: 0 }, factuality: { high: 1, mixed: 0, low: 0, unrated: 0 },
    ownership: { private: 1 }, region: { XK: 1 },
  },
  tone: { negative: 0, neutral: 1, positive: 0 },
  sources: [{ slug: "koha", name: "KOHA", bias: "center", country: "XK" }],
  blindspots, followed, articles: [article], entities: [], topics: [], related: [],
});
const feed = (followed: Record<BiasGroup, number>, items: Blindspots["items"] = []): Blindspots =>
  ({ method: "the rule", method_sq: "rregulli", followed, min_followed: 3, items });

function open(path: string, answers: Record<string, unknown>) {
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input instanceof Request ? input.url : input);
    const key = Object.keys(answers).find((k) => url.includes(k));
    return new Response(JSON.stringify(key ? answers[key] : []), { headers: { "content-type": "application/json" } });
  }));
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/stories/:id" element={<StoryPage />} />
          <Route path="/blindspot" element={<BlindspotPage />} />
          <Route path="/my-news" element={<MyNewsPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  localStorage.clear();
  usePreferences.setState({ theme: "system", lens: null });
  useReadingStore.setState({ entries: [] });
});
afterEach(() => vi.unstubAllGlobals());

describe("a story nobody on one side reported", () => {
  it("says among how many outlets we looked, and claims no blindspot", async () => {
    open("/stories/7", { "/stories/7": story(LIVE) });
    const left = await screen.findByRole("region", { name: /^Left/ });
    expect(left).toHaveTextContent("We found no report by the 2 outlets we follow on this side.");
    expect(screen.getByRole("region", { name: /^Right/ })).toHaveTextContent(
      "We found no report by the one outlet we follow on this side.",
    );
    expect(document.body).not.toHaveTextContent(/blindspot/i);
  });

  it("does not pretend to follow a side it has no outlet on", async () => {
    open("/stories/7", { "/stories/7": story({ ...LIVE, right: 0 }) });
    expect(await screen.findByRole("region", { name: /^Right/ })).toHaveTextContent("When this story began, GJURMË followed no outlet on this side.");
  });

  it("shows the API's blindspot, with what it rests on", async () => {
    open("/stories/7", { "/stories/7": story(EVEN, [{ kind: "perspective", missing: "right", followed: 3 }]) });
    expect(await screen.findByText("Blindspot: few of the 3 right-leaning outlets we follow covered this")).toBeInTheDocument();
  });
});

describe("the blindspot page", () => {
  it("explains instead of showing an empty column for a side with too few outlets", async () => {
    open("/blindspot", { "/blindspots": feed(LIVE) });
    const why = await screen.findByRole("region", { name: "Left and right blindspots" });
    expect(why).toHaveTextContent(/Rated left: 2, rated right: 1\. .* at least 3 outlets/);
    expect(screen.queryByRole("region", { name: /^For the (left|right)/ })).toBeNull();
    expect(screen.getByRole("region", { name: /^By region/ })).toBeInTheDocument();
  });

  it("shows the side that can be judged beside the reason the other cannot", async () => {
    open("/blindspot", { "/blindspots": feed({ ...EVEN, right: 1 }) });
    expect(await screen.findByRole("region", { name: "Left and right blindspots" })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: /^For the left/ })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: /^For the right/ })).toBeNull();
  });

  it("shows both columns once both sides have enough outlets", async () => {
    open("/blindspot", { "/blindspots": feed(EVEN) });
    expect(await screen.findByRole("region", { name: /^For the left/ })).toHaveTextContent("None in this period.");
    expect(screen.getByRole("region", { name: /^For the right/ })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Left and right blindspots" })).toBeNull();
  });
});

describe("my news bias", () => {
  it("suggests stories a country missed while no side can be judged", async () => {
    useReadingStore.setState({ entries: [{ s: "koha", st: 7, t: null, at: Date.now() }] });
    const missed = story(LIVE, [{ kind: "region", missing: "AL", followed: 7 }]);
    open("/my-news", { "/blindspots": feed(LIVE, [missed]), "/sources": [{ slug: "koha", name: "KOHA", bias: "center" }] });
    const card = await screen.findByRole("region", { name: "Step outside your bubble" });
    expect(await within(card).findByRole("link", { name: article.title })).toBeInTheDocument();
    expect(card).toHaveTextContent("a country whose own outlets did not report them");
  });
});
