import { Link, useSearchParams } from "react-router-dom";

import { FilterBar } from "@/features/filters";
import type { Blindspot } from "@/shared/api/types";
import { useTitle } from "@/shared/hooks/useTitle";
import { useApiQuery } from "@/shared/query/apiQuery";
import { formatInt } from "@/shared/lib/format";
import { Card } from "@/ui/Card";
import { BlindspotCard } from "../StoryCard";
import { blindspotKind, blindspotQueries } from "../queries";
import { labels, localName, t } from "@/shared/i18n";

const PRESETS = [3, 7, 30] as const;

const KIND_LABEL = labels({ all: "All", perspective: "Perspective", region: "Region" });
const KINDS: { kind: Blindspot["kind"] | ""; label: keyof typeof KIND_LABEL }[] = [
  { kind: "", label: "all" },
  { kind: "perspective", label: "perspective" },
  { kind: "region", label: "region" },
];

/** The blindspot feed: stories that one side of the spectrum, or one country's outlets, missed. */
export default function BlindspotPage() {
  useTitle(t("Blindspot"), t("Stories one side of the spectrum, or one country's media, barely covered."));
  const [params, setParams] = useSearchParams();
  const kind = blindspotKind(params);
  const query = useApiQuery(blindspotQueries(params).blindspots);
  const items = query.data?.items ?? [];
  const forLeft = items.filter((s) => s.blindspots.some((b) => b.kind === "perspective" && b.missing === "left"));
  const forRight = items.filter((s) => s.blindspots.some((b) => b.kind === "perspective" && b.missing === "right"));
  const byRegion = items.filter((s) => s.blindspots.some((b) => b.kind === "region"));
  // A side with too few followed outlets is never called a blindspot (ADR-040): its column could
  // only ever be empty, which would read as "nothing was missed". Say why instead.
  const data = query.data;
  const judged = (side: "left" | "right") => (data ? data.followed[side] >= data.min_followed : kind === "perspective");

  const setKind = (k: string) =>
    setParams((prev) => {
      const out = new URLSearchParams(prev);
      if (k) out.set("kind", k);
      else out.delete("kind");
      return out;
    });

  const column = (title: string, question: string, list: typeof items, lens: "perspective" | "region") => (
    <Card className="card--bare" title={`${title} · ${formatInt(list.length)}`} question={question} query={query}
      empty={!list.length} emptyText={t("None in this period.")}>
      {() => <div className="blindspot-list">{list.map((s) => <BlindspotCard key={s.id} story={s} lens={lens} />)}</div>}
    </Card>
  );

  return (
    <>
      <div className="page-head">
        <div>
          <h1>{t("Blindspot")}</h1>
          <p>
            {t("Stories that outlets on one side barely covered — or that are about a country whose own outlets did not report them. Reading them is the quickest way out of a news bubble.")}
          </p>
        </div>
      </div>
      <FilterBar presets={PRESETS} defaultDays={7} showSources={false}>
        <div className="segmented" role="group" aria-label={t("Blindspot type")}>
          {KINDS.map((k) => (
            <button key={k.label} type="button" aria-pressed={kind === k.kind} onClick={() => setKind(k.kind)}>
              {KIND_LABEL[k.label]}
            </button>
          ))}
        </div>
      </FilterBar>
      <div className="grid grid--3">
        {/* first: with few leaning outlets it is the column that has stories */}
        {kind !== "perspective" && column(t("By region"), t("About a country whose outlets did not cover them."), byRegion, "region")}
        {kind !== "region" && data && !(judged("left") && judged("right")) && (
          <section className="card card--bare" aria-labelledby="too-few">
            <h2 id="too-few">{t("Left and right blindspots")}</h2>
            <p className="card__question mt-2">
              {t("Not enough outlets to judge. Rated left: {left}, rated right: {right}. We say that a side missed a story only when we follow at least {min} outlets on that side.",
                { left: data.followed.left, right: data.followed.right, min: data.min_followed })}{" "}
              <Link to="/about#ratings">{t("How outlets are rated")}</Link>
            </p>
          </section>
        )}
        {kind !== "region" && judged("left") && column(t("For the left"), t("Mostly right-leaning outlets covered these; few or no left-leaning ones."), forLeft, "perspective")}
        {kind !== "region" && judged("right") && column(t("For the right"), t("Mostly left-leaning outlets covered these; few or no right-leaning ones."), forRight, "perspective")}
      </div>
      {query.data && <p className="card__foot">{localName(query.data.method, query.data.method_sq)}</p>}
    </>
  );
}
