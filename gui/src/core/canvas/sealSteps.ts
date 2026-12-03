import { type AppShellPage, PAGE } from "@core/app-shell/pages";
import { PROCESS_STEPS, resolveNavCompleted } from "@core/app-shell/processSteps";
import { STEP_NAMES } from "@core/generated/vocabulary";
import type { Badges } from "@core/ree/ReeTypes";
import type { ReeEditorViewModel } from "@core/ree-editor/reeEditorViewModel";

interface SealStepItem {
  key: string;
  label: string;
  done: boolean;
}

type SealStepSpec = { key: string; label: string } & (
  | { page: AppShellPage; done?: never }
  | { page?: never; done: (ree: ReeEditorViewModel) => boolean }
);

const SEAL_STEPS: readonly SealStepSpec[] = [
  { key: PAGE.METADATA, label: STEP_NAMES[PAGE.METADATA], page: PAGE.METADATA },
  {
    key: PAGE.OBSERVE_HARDWARE,
    label: STEP_NAMES[PAGE.OBSERVE_HARDWARE],
    page: PAGE.OBSERVE_HARDWARE,
  },
  { key: PAGE.ACQUIRE_SOURCE, label: STEP_NAMES[PAGE.ACQUIRE_SOURCE], page: PAGE.ACQUIRE_SOURCE },
  {
    key: PAGE.BUILD_EXPERIMENT_ENVIRONMENT,
    label: STEP_NAMES[PAGE.BUILD_EXPERIMENT_ENVIRONMENT],
    page: PAGE.BUILD_EXPERIMENT_ENVIRONMENT,
  },
  { key: "swh", label: "Source identity", done: (ree) => !!ree.spec.swhid },
  { key: PAGE.GENERATE_SBOM, label: STEP_NAMES[PAGE.GENERATE_SBOM], page: PAGE.GENERATE_SBOM },
  {
    key: PAGE.EVALUATE_REPRODUCIBILITY,
    label: STEP_NAMES[PAGE.EVALUATE_REPRODUCIBILITY],
    page: PAGE.EVALUATE_REPRODUCIBILITY,
  },
  { key: PAGE.EXPERIMENTS, label: STEP_NAMES[PAGE.EXPERIMENTS], page: PAGE.EXPERIMENTS },
  {
    key: PAGE.ACTIVATE_EXPERIMENT_ENVIRONMENT,
    label: STEP_NAMES[PAGE.ACTIVATE_EXPERIMENT_ENVIRONMENT],
    page: PAGE.ACTIVATE_EXPERIMENT_ENVIRONMENT,
  },
];

const STEP_BY_PAGE = new Map(PROCESS_STEPS.map((step) => [step.key, step]));

export function buildSealStepItems(ree: ReeEditorViewModel, badges: Badges): SealStepItem[] {
  return SEAL_STEPS.map(({ key, label, page, done }) => {
    const step = page ? STEP_BY_PAGE.get(page) : undefined;
    return {
      key,
      label,
      done: step ? resolveNavCompleted(step, ree, badges) : !!done?.(ree),
    };
  });
}

export { SEAL_STEPS };
