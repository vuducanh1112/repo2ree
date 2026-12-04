import type { ReviewStepKey } from "@core/generated/vocabulary";
import type { ReviewAttempt, ReviewExperimentComparison } from "@core/reviews/Review";
import type { ReviewStepStatus } from "@core/reviews/reviewDag";
import { experimentReviewStatus, reproducedExperimentCount } from "@core/reviews/reviewStatuses";
import { Ic } from "../../../shared/components/Icon";
import styles from "./ReviewConsole.module.css";

const VERDICT_LABEL: Partial<Record<ReviewStepStatus, string>> = {
  ready: "Ready",
  queued: "Queued",
  running: "Running",
  identical: "Identical",
  reproduced: "Reproduced",
  different: "Different",
  inconclusive: "Inconclusive",
  unavailable: "Locked",
};

export function ExperimentReviewPanel({
  attempt,
  experimentNames,
  statuses,
  sweeping,
  canRun,
  onRun,
  onRunAll,
}: {
  attempt: ReviewAttempt | undefined;
  experimentNames: readonly string[];
  statuses: Readonly<Record<ReviewStepKey, ReviewStepStatus>>;
  sweeping: boolean;
  canRun: boolean;
  onRun: (experimentName: string) => void;
  onRunAll: () => void;
}) {
  if (experimentNames.length === 0) return null;
  const reproduced = reproducedExperimentCount(attempt);

  return (
    <div className={styles.results}>
      <div className={styles.resultsHead}>
        <span className={styles.resultsCount}>
          RESULTS · {reproduced}/{experimentNames.length} REPRODUCED
        </span>
        <button
          type="button"
          onClick={onRunAll}
          disabled={!canRun || sweeping}
          aria-label="Reproduce all experiments"
          className={styles.runAll}
        >
          {sweeping ? Ic.loader(12) : Ic.play(12)}
          <span>{sweeping ? "Running all" : "Run all"}</span>
        </button>
      </div>

      {experimentNames.map((name) => (
        <ExperimentRow
          key={name}
          name={name}
          status={experimentReviewStatus(attempt, name, statuses)}
          comparison={attempt?.experimentComparisons.find((entry) => entry.experimentName === name)}
          canRun={canRun && !sweeping}
          onRun={onRun}
        />
      ))}
    </div>
  );
}

function ExperimentRow({
  name,
  status,
  comparison,
  canRun,
  onRun,
}: {
  name: string;
  status: ReviewStepStatus;
  comparison: ReviewExperimentComparison | undefined;
  canRun: boolean;
  onRun: (experimentName: string) => void;
}) {
  const label = VERDICT_LABEL[status] ?? status;
  const disabled = !canRun || status === "unavailable" || status === "running";

  return (
    <div className={styles.experiment}>
      <span className={styles.experimentName} title={name}>
        {name}
      </span>
      {comparison ? <CriterionNote comparison={comparison} /> : null}
      <span className={styles.verdict} data-status={status}>
        {label.toUpperCase()}
      </span>
      <button
        type="button"
        onClick={() => onRun(name)}
        disabled={disabled}
        aria-label={`Reproduce experiment ${name}`}
        className={styles.runOne}
      >
        {comparison ? "Re-run" : "Run"}
      </button>
    </div>
  );
}

function CriterionNote({ comparison }: { comparison: ReviewExperimentComparison }) {
  const verification = comparison.verification;
  if (!verification) {
    return <span className={styles.criterion}>not verified yet</span>;
  }
  const criterion = verification.verifyScriptPath.trim();
  const note =
    verification.expectedVerifyScriptDigest == null
      ? "the author verified no outputs"
      : verification.verifyScriptDigest !== verification.expectedVerifyScriptDigest
        ? "criterion changed"
        : `${criterion} ${verification.verdict}`;

  return (
    <span
      className={styles.criterion}
      title={`criterion: ${criterion}${
        verification.verifyScriptDigest ? ` (${verification.verifyScriptDigest})` : ""
      }`}
    >
      {note}
    </span>
  );
}
