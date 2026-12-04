import type {
  ReviewActivationOutcome,
  ReviewAttempt,
  ReviewBuildComparison,
  ReviewExperimentComparison,
  ReviewPackageDelta,
  ReviewStepState,
} from "@core/reviews/Review";
import type {
  ActivationOutcomeWire,
  ExperimentComparisonWire,
  ExperimentEnvironmentComparisonWire,
  PackageDeltaWire,
  ReviewRecordWire,
  ReviewStepStateWire,
} from "@shell/infra/api/apiTypes";

export function mapReviewRecord(wire: ReviewRecordWire): ReviewAttempt {
  const comparison = wire.source_comparison;
  return {
    reviewId: wire.review_id,
    createdAt: wire.created_at,
    updatedAt: wire.updated_at,
    status: wire.status,
    steps: (wire.steps ?? []).map(mapStepState),
    sourceComparison: comparison
      ? {
          basis: comparison.basis ?? "independent",
          expectedSwhid: comparison.expected_swhid ?? undefined,
          observedSwhid: comparison.observed_swhid ?? undefined,
          verdict: comparison.verdict,
        }
      : undefined,
    experimentEnvironmentComparison: wire.experiment_environment_comparison
      ? mapBuildComparison(wire.experiment_environment_comparison)
      : undefined,
    activationOutcome: wire.activation_outcome
      ? mapActivationOutcome(wire.activation_outcome)
      : undefined,
    experimentComparisons: (wire.experiment_comparisons ?? []).map(mapExperimentComparison),
    failure: wire.failure ?? undefined,
  };
}

function mapExperimentComparison(wire: ExperimentComparisonWire): ReviewExperimentComparison {
  return {
    sourceBasis: wire.source_basis,
    experimentEnvironmentBasis: wire.experiment_environment_basis,
    verdict: wire.verdict,
    experimentName: wire.experiment_name,
    verification: wire.verification
      ? {
          outputsBasis: wire.verification.outputs_basis,
          verdict: wire.verification.verdict,
          verifyScriptPath: wire.verification.verify_script_path,
          expectedVerifyScriptDigest: wire.verification.expected_verify_script_digest ?? undefined,
          verifyScriptDigest: wire.verification.verify_script_digest ?? undefined,
          exitCode: wire.verification.exit_code ?? undefined,
        }
      : undefined,
    runExitCode: wire.run_exit_code ?? undefined,
    expectedOutputDigest: wire.expected_output_digest ?? undefined,
    observedOutputDigest: wire.observed_output_digest ?? undefined,
    experimentEnvironmentDigest: wire.experiment_environment_digest ?? undefined,
  };
}

function mapStepState(wire: ReviewStepStateWire): ReviewStepState {
  return { step: wire.step, status: wire.status, failure: wire.failure ?? undefined };
}

function mapBuildComparison(wire: ExperimentEnvironmentComparisonWire): ReviewBuildComparison {
  return {
    basis: wire.basis ?? "independent",
    verdict: wire.verdict,
    expectedArtifactDigest: wire.expected_artifact_digest ?? undefined,
    observedArtifactDigest: wire.observed_artifact_digest ?? undefined,
    matched: wire.matched ?? 0,
    missingCount: wire.missing_count ?? 0,
    extraCount: wire.extra_count ?? 0,
    versionMismatchCount: wire.version_mismatch_count ?? 0,
    advisoryCount: wire.advisory_count ?? 0,
    missing: (wire.missing ?? []).map(mapPackageDelta),
    extra: (wire.extra ?? []).map(mapPackageDelta),
    versionMismatches: (wire.version_mismatches ?? []).map(mapPackageDelta),
  };
}

function mapActivationOutcome(wire: ActivationOutcomeWire): ReviewActivationOutcome {
  return {
    sourceBasis: wire.source_basis,
    experimentEnvironmentBasis: wire.experiment_environment_basis,
    verdict: wire.verdict,
    experimentEnvironmentDigest: wire.experiment_environment_digest ?? undefined,
    exitCode: wire.exit_code ?? undefined,
  };
}

function mapPackageDelta(wire: PackageDeltaWire): ReviewPackageDelta {
  return {
    ecosystem: wire.ecosystem,
    name: wire.name,
    expectedVersion: wire.expected_version ?? undefined,
    observedVersion: wire.observed_version ?? undefined,
  };
}
