import { describe, expect, it } from "vitest";
import type { ReeDocument } from "../../infra/api/apiTypes";
import { fixedDeclarations } from "./fixedDeclarations";
import { mapReeDetailToReeSlices } from "./mapping";

describe("shell/data/ree/mapping", () => {
  it("maps the portable definition into editor slices", () => {
    const ree: ReeDocument = {
      ree_id: "ree-1",
      ree: {
        subject: {
          schema_version: 1,
          definition: {
            ...fixedDeclarations,
            name: "workspace-demo",
            catalog: {
              description: "",
              version: "",
              website: "",
              keywords: [],
              contributors: [],
              dois: [],
            },
            source: { origin_url: "https://example.org/archive.tar.gz", source_type: "tarball" },
            experiments: [],
          },
          receipts: { experiments: {} },
          contents: { entries: [] },
        },
      },
      status: "draft",
      audit: {
        acquire_source: { evidence: "missing", payload: "not_applicable", reasons: [] },
        evaluate_reproducibility: { evidence: "missing", payload: "not_applicable", reasons: [] },
        check_working_environment: {
          evidence: "not_applicable",
          payload: "not_applicable",
          reasons: [],
        },
        build_experiment_environment: {
          evidence: "missing",
          payload: "not_applicable",
          reasons: [],
        },
        generate_sbom: { evidence: "missing", payload: "not_applicable", reasons: [] },
        cross_check_sbom: { evidence: "missing", payload: "not_applicable", reasons: [] },
        activate_experiment_environment: {
          evidence: "missing",
          payload: "not_applicable",
          reasons: [],
        },
        experiments: [],
        freeze_working_environment: {
          evidence: "not_applicable",
          payload: "not_applicable",
          reasons: [],
        },
      },
      steps: {
        steps: [
          {
            key: "acquire_source",
            order: 1,
            requires: [],
            commands: ["acquire-source"],
            optional: false,
            status: "ready",
          },
        ],
        next: "acquire_source",
      },
      workspace_files: [],
      ree_files: [],
    };

    const mapped = mapReeDetailToReeSlices(ree);

    expect(mapped.reeSpec.name).toBe("workspace-demo");
    expect(mapped.reeSpec.originUrl).toBe("https://example.org/archive.tar.gz");
    expect(mapped.workspaceSourceState.sourceAvailable).toBe(false);
    expect(mapped.steps.next).toBe("acquire_source");
    expect(mapped.steps.steps.map((step) => step.status)).toEqual(["ready"]);
  });

  it("reads source availability from evidence standing, not sealed payload", () => {
    const ree: ReeDocument = {
      ree_id: "ree-1",
      ree: {
        subject: {
          schema_version: 1,
          definition: {
            ...fixedDeclarations,
            name: "workspace-demo",
            catalog: {
              description: "",
              version: "",
              website: "",
              keywords: [],
              contributors: [],
              dois: [],
            },
            source: { source_type: "tarball" },
            experiments: [],
          },
          receipts: { experiments: {} },
          contents: { entries: [] },
        },
      },
      status: "draft",
      audit: {
        acquire_source: { evidence: "current", payload: "not_applicable", reasons: [] },
        evaluate_reproducibility: { evidence: "missing", payload: "not_applicable", reasons: [] },
        check_working_environment: {
          evidence: "not_applicable",
          payload: "not_applicable",
          reasons: [],
        },
        build_experiment_environment: {
          evidence: "missing",
          payload: "not_applicable",
          reasons: [],
        },
        generate_sbom: { evidence: "missing", payload: "not_applicable", reasons: [] },
        cross_check_sbom: { evidence: "missing", payload: "not_applicable", reasons: [] },
        activate_experiment_environment: {
          evidence: "missing",
          payload: "not_applicable",
          reasons: [],
        },
        experiments: [],
        freeze_working_environment: {
          evidence: "not_applicable",
          payload: "not_applicable",
          reasons: [],
        },
      },
      steps: { steps: [], next: null },
      workspace_files: [],
      ree_files: [],
    };

    const mapped = mapReeDetailToReeSlices(ree);

    expect(mapped.workspaceSourceState.sourceAvailable).toBe(true);
    expect(mapped.workspaceSourceState.sourceIncluded).toBe(false);
    expect(mapped.stepEvidence).toEqual({
      acquire_source: "current",
      evaluate_reproducibility: "missing",
      check_working_environment: "not_applicable",
      build_experiment_environment: "missing",
      generate_sbom: "missing",
      cross_check_sbom: "missing",
      activate_experiment_environment: "missing",
      freeze_working_environment: "not_applicable",
    });
  });
});
