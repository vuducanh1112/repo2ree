import { type AppShellPage, PAGE } from "@core/app-shell/pages";
import { useReeId } from "@shell/data/apiRuntime";
import { type ComponentType, type LazyExoticComponent, lazy } from "react";
import { useStepPageController } from "../../hooks/useStepPageController";
import type { StepPageProps } from "../sharedStepUi";
import type {
  ExperimentsPageContainerProps,
  HardwareBomPageContainerProps,
  MetadataPageContainerProps,
  StepPageContainerProps,
} from "./controllerContracts";
import { ContentSection } from "./shared";

const PageMetadataEntry = lazy(() =>
  import("../metadata/MetadataPage").then(({ PageMetadataEntry: Page }) => ({ default: Page })),
);
const PageExperiments = lazy(() =>
  import("../experiments/ExperimentsPage").then(({ PageExperiments: Page }) => ({ default: Page })),
);
const PageHardwareBom = lazy(() =>
  import("../hardware-bom/HardwareBomPage").then(({ PageHardwareBom: Page }) => ({
    default: Page,
  })),
);
const PageRepoAnalysis = lazy(() =>
  import("../repo-analysis/RepoAnalysisPage").then(({ PageRepoAnalysis: Page }) => ({
    default: Page,
  })),
);
const PageBuildExperimentEnvironment = lazy(() =>
  import("../build-experiment-environment/BuildExperimentEnvironmentPage").then(
    ({ PageBuildExperimentEnvironment: Page }) => ({
      default: Page,
    }),
  ),
);
const PageGenerateSbom = lazy(() =>
  import("../generate-sbom/GenerateSbomPage").then(({ PageGenerateSbom: Page }) => ({
    default: Page,
  })),
);
const PageTestActivation = lazy(() =>
  import("../test-activation/ActivationTestPage").then(({ PageTestActivation: Page }) => ({
    default: Page,
  })),
);

const STEP_PAGE_COMPONENTS: Partial<
  Record<AppShellPage, LazyExoticComponent<ComponentType<StepPageProps>>>
> = {
  [PAGE.EVALUATE_REPRODUCIBILITY]: PageRepoAnalysis,
  [PAGE.BUILD_EXPERIMENT_ENVIRONMENT]: PageBuildExperimentEnvironment,
  [PAGE.GENERATE_SBOM]: PageGenerateSbom,
  [PAGE.ACTIVATE_EXPERIMENT_ENVIRONMENT]: PageTestActivation,
};

export function MetadataPageContainer({
  reeIntent,
  stepRuns,
  uiChrome,
  commands,
}: MetadataPageContainerProps) {
  const { focusedField, locked } = uiChrome;
  const { reeSpec } = reeIntent;
  const badges = stepRuns.badges ?? {};

  return (
    <PageMetadataEntry
      reeSpec={reeSpec}
      locked={locked}
      badges={badges}
      focusedField={focusedField}
      onReeChange={commands.setReeSpec}
      onGoPage={commands.setPage}
      onFocusedFieldChange={commands.setFocusedField}
    />
  );
}

export function ExperimentsPageContainer({
  reeIntent,
  stepRuns,
  uiChrome,
  commands,
  workspaceRemote,
}: ExperimentsPageContainerProps) {
  const reeId = useReeId();
  const { focusedField, locked } = uiChrome;
  const { reeSpec } = reeIntent;
  const badges = stepRuns.badges ?? {};
  const { workspaceFiles } = workspaceRemote;

  return (
    <PageExperiments
      reeId={reeId}
      reeSpec={reeSpec}
      locked={locked}
      badges={badges}
      focusedField={focusedField}
      workspaceFiles={workspaceFiles}
      onReeChange={commands.setReeSpec}
      onGoPage={commands.setPage}
      onFocusedFieldChange={commands.setFocusedField}
      onBeforeRun={commands.flushReeIntent}
      onPersistWorkspaceFile={commands.onPersistWorkspaceFile}
    />
  );
}

export function HardwareBomPageContainer({
  ree,
  uiChrome,
  commands,
}: HardwareBomPageContainerProps) {
  const { focusedField, locked } = uiChrome;

  return (
    <PageHardwareBom
      ree={ree}
      locked={locked}
      focusedField={focusedField}
      onReeSpecChange={commands.setReeSpec}
      onFocusedFieldChange={commands.setFocusedField}
    />
  );
}

export function StepPageContainer(props: StepPageContainerProps) {
  const { ree, workspaceRemote, stepRuns, commands, currentReeFiles } = props;
  const badges = stepRuns.badges ?? {};
  const { workspaceFiles, workspaceSourceState, artifactStatus } = workspaceRemote;

  const stepPageController = useStepPageController(props);

  if (!stepPageController) {
    return null;
  }

  const {
    step,
    log,
    running,
    runDone,
    runFailed,
    badge,
    ts,
    missing,
    params,
    setParam,
    goToRequirements,
  } = stepPageController;

  const StepPageComponent = STEP_PAGE_COMPONENTS[step.key];
  if (!StepPageComponent) {
    return null;
  }

  return (
    <ContentSection>
      <StepPageComponent
        step={step}
        ree={ree}
        badges={badges}
        workspaceFiles={workspaceFiles}
        reeFiles={currentReeFiles}
        workspaceSourceState={workspaceSourceState}
        artifactStatus={artifactStatus}
        evaluationState={ree.evaluation}
        log={log}
        running={running}
        runDone={runDone}
        runFailed={runFailed}
        badge={badge}
        ts={ts}
        onRun={commands.onRunStep}
        onCancel={commands.onCancelAction}
        onGo={commands.setPage}
        onGoFields={goToRequirements}
        onReeSpecChange={commands.setReeSpec}
        onPersistWorkspaceFile={commands.onPersistWorkspaceFile}
        missing={missing}
        params={params}
        setParam={setParam}
      />
    </ContentSection>
  );
}
