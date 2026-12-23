/** Mirrors backend/src/gjurme/api/schemas.py — the public API contract. */

export type EntityType = "person" | "organization" | "location";
export type SentimentLabel = "negative" | "neutral" | "positive";

export interface DateRange {
  start: string;
  end: string;
  days: number;
}

export interface EntityRef {
  id: number;
  name: string;
  type: EntityType;
}

export interface EntityStat extends EntityRef {
  mentions: number;
  previous: number;
  change: number | null;
  avg_sentiment: number | null;
  sources: number;
}

export interface Overview {
  range: DateRange;
  articles_total: number;
  articles: number;
  unique_stories: number;
  today: number;
  yesterday: number;
  sources: number;
  enriched: number;
  enriched_share: number | null;
  sentiment: { negative: number; neutral: number; positive: number; average: number | null };
  top_topic: { slug: string; name_en: string; name_sq: string; articles: number; share: number | null } | null;
  top_entity: EntityStat | null;
  last_ingested_at: string | null;
}

export interface VolumePoint {
  day: string;
  articles: number;
  stories: number;
  ma7: number | null;
}
export interface VolumeSeries {
  method: string;
  method_sq: string;
  series: VolumePoint[];
}

export interface SentimentPoint {
  day: string;
  negative: number;
  neutral: number;
  positive: number;
  average: number | null;
  ma7: number | null;
}
export interface SentimentSeries {
  method: string;
  method_sq: string;
  series: SentimentPoint[];
}
export interface SentimentGroup {
  key: string;
  n: number;
  average: number | null;
  negative: number;
  neutral: number;
  positive: number;
}
export interface SentimentGroups {
  group_by: string;
  groups: SentimentGroup[];
}
export interface SentimentShift {
  method: string;
  method_sq: string;
  window_days: number;
  items: {
    slug: string;
    name_en: string;
    name_sq: string;
    current: number | null;
    previous: number | null;
    n_current: number;
    n_previous: number;
    delta: number | null;
  }[];
}

export interface TopicStat {
  slug: string;
  name_en: string;
  name_sq: string;
  articles: number;
  previous: number;
  share: number | null;
  change: number | null;
  avg_sentiment: number | null;
  negative: number;
  positive: number;
}

export interface TopicMomentum {
  method: string;
  method_sq: string;
  window_days: number;
  items: { slug: string; name_en: string; name_sq: string; current: number; previous: number; growth: number | null }[];
}

export interface TopicDetail {
  topic: { id: number; slug: string; name_en: string; name_sq: string; description: string; description_sq: string };
  series: { day: string; articles: number; avg_sentiment: number | null }[];
  top_entities: (EntityRef & { mentions: number })[];
  sources: { slug: string; name: string; articles: number; avg_sentiment: number | null }[];
}

export interface EntitySpike extends EntityRef {
  last_24h: number;
  baseline_mean: number | null;
  baseline_std: number | null;
  z: number | null;
  is_spike: boolean;
}
export interface EntitySpikes {
  method: string;
  method_sq: string;
  as_of: string;
  items: EntitySpike[];
}

export interface EntityDetail {
  entity: EntityRef & { first_seen_at: string };
  mentions: number;
  avg_sentiment: number | null;
  series: { day: string; mentions: number; avg_sentiment: number | null }[];
  co_mentions: (EntityRef & { together: number })[];
  topics: { slug: string; name_en: string; name_sq: string; articles: number }[];
  sources: { slug: string; name: string; articles: number; avg_sentiment: number | null }[];
}

export interface CoOccurrence {
  a_id: number;
  a_name: string;
  a_type: EntityType;
  b_id: number;
  b_name: string;
  b_type: EntityType;
  together: number;
}

export type BiasRating = "left" | "lean_left" | "center" | "lean_right" | "right" | "unrated";
export type BiasGroup = "left" | "center" | "right" | "unrated";
export type FactualityRating = "very_high" | "high" | "mixed" | "low" | "very_low" | "unrated";
export type OwnershipType =
  | "private"
  | "media_group"
  | "public"
  | "state"
  | "public_international"
  | "nonprofit"
  | "unknown";

export interface SourceStat {
  slug: string;
  name: string;
  homepage_url: string;
  language: string;
  country: string;
  is_active: boolean;
  verification_status: string;
  last_success_at: string | null;
  consecutive_failures: number;
  bias: BiasRating;
  factuality: FactualityRating;
  ownership: OwnershipType;
  owner: string | null;
  /** Stories (started in the range) this outlet covered. */
  stories: number;
  /** Stories covered by 2+ outlets that this outlet published first. */
  first_reports: number;
  articles: number;
  original: number;
  per_day: number | null;
  avg_sentiment: number | null;
  negative: number;
  neutral: number;
  positive: number;
  last_article_at: string | null;
  top_topics: { slug: string; articles: number; name_en: string; name_sq: string }[];
}

export interface ArticleSummary {
  id: number;
  title: string;
  url: string;
  published_at: string;
  published_at_estimated: boolean;
  language: string;
  summary_en: string | null;
  summary_sq: string | null;
  sentiment_label: SentimentLabel | null;
  sentiment_score: number | null;
  event_type: string | null;
  enrichment_status: string;
  duplicate_of_id: number | null;
  story_id: number | null;
  source_slug: string;
  source_name: string;
  topic_slug: string | null;
  topic_name: string | null;
  topic_name_sq: string | null;
}

// ---------------------------------------------------------------------------------------------
// Stories
// ---------------------------------------------------------------------------------------------
/** Distinct outlets that covered a story, split four ways. */
export interface Coverage {
  bias: Record<BiasGroup, number>;
  factuality: { high: number; mixed: number; low: number; unrated: number };
  ownership: Partial<Record<OwnershipType, number>>;
  /** By the outlet's country: XK, AL, MK, REG … */
  region: Record<string, number>;
}

export interface Blindspot {
  kind: "perspective" | "region";
  /** perspective: "left" | "right" (the side that barely covered it); region: a country code. */
  missing: string;
  /** How many outlets of that side or country the site followed then: what the claim rests on. */
  followed: number;
}

export interface StorySummary {
  id: number;
  title: string;
  url: string;
  language: string;
  summary_en: string | null;
  summary_sq: string | null;
  /** The story's own summary from all its outlets' reports, or its lead article's (ADR-035). */
  summary_scope: "story" | "article" | null;
  /** With `summary_scope` "story": the outlets it was written from. */
  summary_outlets: number | null;
  /** The photo an outlet put in its own feed entry, at the outlet's address (ADR-030). */
  image_url: string | null;
  source_slug: string;
  source_name: string;
  first_published_at: string;
  last_published_at: string;
  article_count: number;
  source_count: number;
  topic_slug: string | null;
  topic_name: string | null;
  topic_name_sq: string | null;
  /** Null when the outlets' times cannot tell who was first. */
  first_source_slug: string | null;
  first_source_name: string | null;
  coverage: Coverage;
  tone: { negative: number; neutral: number; positive: number };
  sources: { slug: string; name: string; bias: BiasRating; country: string }[];
  blindspots: Blindspot[];
}

export interface StoryArticle {
  id: number;
  title: string;
  url: string;
  published_at: string;
  language: string;
  summary_en: string | null;
  summary_sq: string | null;
  image_url: string | null;
  sentiment_label: SentimentLabel | null;
  source_slug: string;
  source_name: string;
  source_country: string;
  source_bias: BiasRating;
  source_factuality: FactualityRating;
  source_ownership: OwnershipType;
  is_first: boolean;
}

export interface StoryDetail extends StorySummary {
  /** The outlets the site followed when the story began, by perspective group. */
  followed: Record<BiasGroup, number>;
  articles: StoryArticle[];
  entities: (EntityRef & { articles: number })[];
  topics: { slug: string; name_en: string; name_sq: string; articles: number }[];
  related: StorySummary[];
}

export interface Blindspots {
  method: string;
  method_sq: string;
  /** The outlets the site follows, by perspective group. */
  followed: Record<BiasGroup, number>;
  /** A side or a country with fewer followed outlets is never called a blindspot. */
  min_followed: number;
  items: StorySummary[];
}

export interface SourceProfile {
  slug: string;
  name: string;
  homepage_url: string;
  language: string;
  country: string;
  is_active: boolean;
  verification_status: string;
  last_success_at: string | null;
  bias: BiasRating;
  factuality: FactualityRating;
  ownership: OwnershipType;
  owner: string | null;
  ratings_note: string | null;
  range: DateRange;
  articles: number;
  avg_sentiment: number | null;
  stories: number;
  first_reports: number;
  exclusives: number;
  coverage_share: number | null;
  top_topics: { slug: string; name_en: string; name_sq: string; articles: number }[];
  top_entities: (EntityRef & { mentions: number })[];
  overlap: { slug: string; name: string; bias: BiasRating; shared: number }[];
  recent_stories: StorySummary[];
}

export interface ArticleDetail extends ArticleSummary {
  countries: string[];
  enrichment_confidence: number | null;
  feed_categories: string[];
  author: string | null;
  enriched_at: string | null;
  /** How topics, tone and names were assigned: an LLM ("ai") or keyword rules ("rules"). */
  analysis_method: "ai" | "rules" | null;
  analysis_model: string | null;
  source_url: string;
  topics: { slug: string; name_en: string; name_sq: string; is_primary: boolean }[];
  entities: EntityRef[];
  related: {
    id: number;
    title: string;
    url: string;
    published_at: string;
    source_slug: string;
    source_name: string;
  }[];
}

export interface Page<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
  pages: number;
}

export interface PublicStatus {
  status: "ok" | "degraded" | "stale";
  last_run_at: string | null;
  last_run_status: string | null;
  last_success_at: string | null;
  minutes_since_success: number | null;
  scheduler_heartbeat_at: string | null;
  articles_last_24h: number;
  enrichment_backlog: number;
  sources: {
    slug: string;
    name: string;
    is_active: boolean;
    verification_status: string;
    last_success_at: string | null;
    consecutive_failures: number;
  }[];
  analysis: AnalysisMode;
  demo_data: boolean;
  version: string;
}

export interface AnalysisMode {
  mode: "ai" | "rules" | "mixed" | "none";
  rule_based_share: number | null;
  model: string | null;
  front_page: FrontPageAnalysis;
}

/** The articles of the stories on the front page (2+ outlets, last 3 days): the model goes to these first. */
export interface FrontPageAnalysis {
  days: number;
  min_sources: number;
  stories: number;
  articles: number;
  ai_share: number | null;
  headline_ai_share: number | null;
}

export interface TaxonomyTopic {
  slug: string;
  name_en: string;
  name_sq: string;
  description: string;
}
