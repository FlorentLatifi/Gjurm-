import { useTitle } from "@/shared/hooks/useTitle";
import { t } from "@/shared/i18n";

import type { useStatus } from "../api";
import "./outage.css";

/** The hour in Albania, e.g. 16:41; written the same in both languages. */
const hour = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", timeZone: "Europe/Tirane" });

/**
 * In place of a page with nothing to show: a notice to readers, set as the front page's lead.
 * It says whose fault it is, what the reader has to do (nothing) and when the page last tried.
 * Its own chunk (app/router): nobody downloads it while all is well.
 */
export default function OutagePage({ status, onRetry }: {
  /** The page's own reading of the status: a second one would ask the API again. */
  status: ReturnType<typeof useStatus>;
  onRetry: () => void;
}) {
  const { isFetching: asking, errorUpdatedAt: triedAt, refetch } = status;
  const ask = () => {
    void refetch();
    onRetry();
  };
  useTitle(t("The news cannot be shown right now"));
  return (
    <section className="outage" aria-labelledby="outage-title">
      <p className="outage__kicker">
        {/* the ë's two marks, one of them not printed */}
        <span className="outage__marks" aria-hidden="true" />
        {t("Notice to readers")}
      </p>
      {/* the button is outside: a screen reader reads an alert again whenever its text changes */}
      <div role="alert">
        <h1 id="outage-title">{t("The news cannot be shown right now")}</h1>
        <p className="outage__text">
          {t("GJURMË cannot reach its own database, so the stories do not open. The fault is ours, not your connection’s.")}
        </p>
        <p className="outage__text">
          {t("You do not need to reload: this page asks again every 5 minutes and shows the news as soon as it is back.")}
        </p>
      </div>
      <p className="outage__foot">
        {/* not `disabled`: that would drop the keyboard focus */}
        <button type="button" className="btn" aria-disabled={asking} onClick={() => !asking && ask()}>
          {asking ? t("Asking…") : t("Ask now")}
        </button>
        {triedAt > 0 && <span>{t("Last tried at {time}", { time: hour.format(triedAt) })}</span>}
      </p>
    </section>
  );
}
