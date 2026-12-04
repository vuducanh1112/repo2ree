export type ExperimentRunPhase = "run" | "verify";

export interface ExperimentRunOutputs {
  phase: ExperimentRunPhase;
  subjectName: string;
  exitCode: number | null;
  verdict?: "pass" | "fail";
  experimentEnvironmentPath?: string;
}
