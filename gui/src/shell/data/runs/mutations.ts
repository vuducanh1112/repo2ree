import type { ReeRunOperation } from "@core/generated/vocabulary";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useReeRuntime } from "../apiRuntime";
import { resolveReeId } from "../client";
import { queryKeys } from "../queryKeys";
import { useReeRunsClient } from "./client";

type ReeRunParams = Record<string, string | boolean | number | null | undefined>;

export function useStartReeRunMutation(reeId?: string) {
  const runtime = useReeRuntime();
  const executionRunsClient = useReeRunsClient();
  const queryClient = useQueryClient();
  const resolvedReeId = resolveReeId(runtime, reeId);

  return useMutation({
    mutationFn: ({
      scriptKey,
      params = {},
    }: {
      scriptKey: ReeRunOperation;
      params?: ReeRunParams;
    }) => executionRunsClient.startReeRun(resolvedReeId, scriptKey, params),
    onSuccess: async (run) => {
      queryClient.setQueryData(queryKeys.stepRuns(resolvedReeId, run.runId), run);
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: queryKeys.stepRuns(resolvedReeId, run.runId) }),
        queryClient.invalidateQueries({ queryKey: queryKeys.reeRuns(resolvedReeId) }),
      ]);
    },
  });
}

export function useStartExperimentRunMutation(reeId?: string) {
  const runtime = useReeRuntime();
  const executionRunsClient = useReeRunsClient();
  const queryClient = useQueryClient();
  const resolvedReeId = resolveReeId(runtime, reeId);

  return useMutation({
    mutationFn: ({ experimentName }: { experimentName: string }) =>
      executionRunsClient.startExperimentRun(resolvedReeId, experimentName),
    onSuccess: ({ reeId: startedReeId, run }) => {
      queryClient.setQueryData(queryKeys.stepRuns(startedReeId, run.runId), run);
      void queryClient.invalidateQueries({ queryKey: queryKeys.reeRuns(startedReeId) });
    },
  });
}

export function useStartExperimentVerificationMutation(reeId?: string) {
  const runtime = useReeRuntime();
  const executionRunsClient = useReeRunsClient();
  const queryClient = useQueryClient();
  const resolvedReeId = resolveReeId(runtime, reeId);

  return useMutation({
    mutationFn: ({ experimentName }: { experimentName: string }) =>
      executionRunsClient.startExperimentVerification(resolvedReeId, experimentName),
    onSuccess: ({ reeId: startedReeId, run }) => {
      queryClient.setQueryData(queryKeys.stepRuns(startedReeId, run.runId), run);
      void queryClient.invalidateQueries({ queryKey: queryKeys.reeRuns(startedReeId) });
    },
  });
}

export function useCancelReeRunMutation(reeId?: string) {
  const runtime = useReeRuntime();
  const executionRunsClient = useReeRunsClient();
  const queryClient = useQueryClient();
  const resolvedReeId = resolveReeId(runtime, reeId);

  return useMutation({
    mutationFn: async ({ runId }: { runId: string }) => {
      const status = await executionRunsClient.cancelReeRun(resolvedReeId, runId);
      return { runId, status };
    },
    onSuccess: async ({ runId }) => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: queryKeys.stepRuns(resolvedReeId, runId) }),
        queryClient.invalidateQueries({ queryKey: queryKeys.reeRuns(resolvedReeId) }),
      ]);
    },
  });
}
