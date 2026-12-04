import type { StepKey } from "@core/generated/vocabulary";

export const REE_STEP_KEYS = [
  "evaluate_reproducibility",
  "build_experiment_environment",
  "generate_sbom",
  "activate_experiment_environment",
] as const satisfies readonly StepKey[];

export type ReeStepKey = (typeof REE_STEP_KEYS)[number];

export interface ReeStepParamsByKey {
  evaluate_reproducibility: {
    strict: boolean;
  };
  build_experiment_environment: Record<string, never>;
  generate_sbom: Record<string, never>;
  activate_experiment_environment: Record<string, never>;
}

export type ReeStepParams = {
  [K in ReeStepKey]: ReeStepParamsByKey[K];
};
