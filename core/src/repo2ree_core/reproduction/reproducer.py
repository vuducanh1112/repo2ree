from __future__ import annotations

from collections.abc import Sequence

from repo2ree_core.persistence.layout import (
    ACQUIRE_SCRIPT_FILENAME,
    ARTIFACTS_DIRNAME,
    BUNDLE_ACQUIRE_ENTRY_PATH,
    BUNDLE_MATERIALIZE_ENTRY_PATH,
    BUNDLE_REPRODUCER_README_ENTRY_PATH,
    BUNDLE_REPRODUCER_SCRIPT_ENTRY_PATH,
    MATERIALIZE_SCRIPT_FILENAME,
    OVERLAY_DIRNAME,
    SNAPSHOT_FILENAME,
    UPSTREAM_DIRNAME,
    WORKSPACE_DIRNAME,
)
from repo2ree_core.reproduction.acquire_source import build_acquire_sh
from repo2ree_core.reproduction.commands import (
    ACQUIRE_SOURCE,
    ACTIVATE_EXPERIMENT_ENVIRONMENT,
    BUILD_EXPERIMENT_ENVIRONMENT,
    CHECK_WORKING_ENVIRONMENT,
    MATERIALIZE_WORKSPACE,
    REPRODUCTION_COMMANDS,
    RUN_EXPERIMENT,
)
from repo2ree_core.reproduction.materialize_workspace import build_materialize_sh
from repo2ree_core.reproduction.shell import assert_no_placeholders, shell_single_quote, shell_text
from repo2ree_ree.reserved_paths import (
    RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT,
    RESERVED_BUILD_EXPERIMENT_ENVIRONMENT_SCRIPT,
    RESERVED_CHECK_WORKING_ENVIRONMENT_SCRIPT,
    RESERVED_LAUNCH_SCRIPT,
)

_FIELD_SEP = "\t"

_VERB_FUNCTIONS = {
    ACQUIRE_SOURCE.name: "do_acquire",
    MATERIALIZE_WORKSPACE.name: "do_materialize",
    CHECK_WORKING_ENVIRONMENT.name: "do_check",
    BUILD_EXPERIMENT_ENVIRONMENT.name: "do_build",
    ACTIVATE_EXPERIMENT_ENVIRONMENT.name: "do_activate",
}


def _dispatch_arms() -> str:
    arms: list[str] = []
    for command in REPRODUCTION_COMMANDS:
        if command.name == RUN_EXPERIMENT.name:
            arms.append(f'  {command.name}) shift; do_experiment "${{1:-}}" ;;')
        else:
            arms.append(f"  {command.name}) {_VERB_FUNCTIONS[command.name]} ;;")
    return "\n".join(arms)


def _list_lines() -> str:
    return "\n".join(f'  say "  {command.name:<33} {command.summary}"' for command in REPRODUCTION_COMMANDS)


def _replace_layout_tokens(text: str) -> str:
    return (
        text.replace("@@ACQUIRE_SCRIPT_FILENAME@@", ACQUIRE_SCRIPT_FILENAME)
        .replace("@@MATERIALIZE_SCRIPT_FILENAME@@", MATERIALIZE_SCRIPT_FILENAME)
        .replace("@@ARTIFACTS_DIRNAME@@", ARTIFACTS_DIRNAME)
        .replace("@@OVERLAY_DIRNAME@@", OVERLAY_DIRNAME)
        .replace("@@SNAPSHOT_FILENAME@@", SNAPSHOT_FILENAME)
        .replace("@@UPSTREAM_DIRNAME@@", UPSTREAM_DIRNAME)
        .replace("@@WORKSPACE_DIRNAME@@", WORKSPACE_DIRNAME)
    )


def build_reproducer_sh(
    *,
    build_experiment_environment_script: str,
    activate_experiment_environment_script: str,
    experiments: Sequence[tuple[str, str, str]],
    experiment_environment_workspace_path: str | None,
    experiment_environment_artifact_basename: str | None,
    launch_script: str = RESERVED_LAUNCH_SCRIPT,
    check_script: str = RESERVED_CHECK_WORKING_ENVIRONMENT_SCRIPT,
) -> bytes:
    experiment_lines = "".join(
        f"{name}{_FIELD_SEP}{run_script}{_FIELD_SEP}{verify_script}\n"
        for name, run_script, verify_script in experiments
        if name and run_script
    )
    header = "\n".join(
        (
            f"BUILD_EXPERIMENT_ENVIRONMENT_SCRIPT={shell_single_quote(build_experiment_environment_script)}",
            f"ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT={shell_single_quote(activate_experiment_environment_script)}",
            f"EXPERIMENT_ENVIRONMENT_WS_PATH={shell_single_quote(experiment_environment_workspace_path or '')}",
            f"EXPERIMENT_ENVIRONMENT_ARTIFACT={shell_single_quote(experiment_environment_artifact_basename or '')}",
            f"LAUNCH_SCRIPT={shell_single_quote(launch_script)}",
            f"CHECK_SCRIPT={shell_single_quote(check_script)}",
        )
    )
    script = (
        _RUN_SH_TEMPLATE.replace("@@HEADER@@", header)
        .replace("@@EXPERIMENTS@@", experiment_lines)
        .replace("@@DISPATCH@@", _dispatch_arms())
        .replace("@@LIST_LINES@@", _list_lines())
    )
    script = _replace_layout_tokens(script)
    script = assert_no_placeholders(script, artifact="run.sh")
    return script.encode("utf-8")


def reproducer_entries(
    *,
    build_experiment_environment_script: str = RESERVED_BUILD_EXPERIMENT_ENVIRONMENT_SCRIPT,
    activate_experiment_environment_script: str = RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT,
    experiments: Sequence[tuple[str, str, str]] = (),
    experiment_environment_workspace_path: str | None = None,
    experiment_environment_artifact_basename: str | None = None,
    origin_url: str = "",
    source_type: str = "",
    revision: str = "",
    swhid: str = "",
    launch_script: str = RESERVED_LAUNCH_SCRIPT,
    check_script: str = RESERVED_CHECK_WORKING_ENVIRONMENT_SCRIPT,
) -> list[tuple[str, bytes]]:
    run_sh = build_reproducer_sh(
        build_experiment_environment_script=build_experiment_environment_script
        or RESERVED_BUILD_EXPERIMENT_ENVIRONMENT_SCRIPT,
        activate_experiment_environment_script=activate_experiment_environment_script
        or RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT,
        experiments=experiments,
        experiment_environment_workspace_path=experiment_environment_workspace_path,
        experiment_environment_artifact_basename=experiment_environment_artifact_basename,
        launch_script=launch_script,
        check_script=check_script,
    )
    acquire_sh = build_acquire_sh(origin_url=origin_url, source_type=source_type, revision=revision, swhid=swhid)
    materialize_sh = build_materialize_sh()
    reproducing_md = _replace_layout_tokens(
        _REPRODUCING_MD.replace("@@LAUNCH@@", _launch_text(launch_script)).replace(
            "@@ENVIRONMENT@@", _working_environment_text(check_script)
        )
    )
    reproducing_md = assert_no_placeholders(reproducing_md, artifact=BUNDLE_REPRODUCER_README_ENTRY_PATH)
    return [
        (BUNDLE_REPRODUCER_SCRIPT_ENTRY_PATH, run_sh),
        (BUNDLE_ACQUIRE_ENTRY_PATH, acquire_sh),
        (BUNDLE_MATERIALIZE_ENTRY_PATH, materialize_sh),
        (BUNDLE_REPRODUCER_README_ENTRY_PATH, reproducing_md.encode("utf-8")),
    ]


def _working_environment_text(check_script: str) -> str:
    return (
        f"The scripts run in whatever shell runs `run.sh`. What they need from it is the author's check, "
        f"`{check_script}` (in `ree/@@OVERLAY_DIRNAME@@/`): `sh run.sh check-working-environment` runs it alone, and "
        "`sh run.sh all` runs it first."
    )


def _launch_text(launch_script: str) -> str:
    return (
        f"The author launched every script through `{launch_script}` (in `ree/@@OVERLAY_DIRNAME@@/`), "
        "and `run.sh` does the same: read it to see the launcher and the options it sets. To change that:\n\n"
        "- `REE_LAUNCH_OPTIONS='--partition=short --account=mylab' sh run.sh all` adds your options to the "
        "launcher's; yours come last, so they win.\n"
        "- `REE_LAUNCH=native sh run.sh all` runs every script directly, on a machine without the launcher.\n"
        "- `REE_LAUNCH='srun -N1 -t 30' sh run.sh all` launches every script with a command of your own instead."
    )


_RUN_SH_TEMPLATE = shell_text("""
    #!/bin/sh
    # repo2ree reproducer — generated at seal time. Runs without a repo2ree install.
    #
    # Layout (siblings of this script):
    #   ree/ree.json          the sealed manifest
    #   ree/@@SNAPSHOT_FILENAME@@    frozen upstream source (omitted for a sourceless seal)
    #   ree/@@OVERLAY_DIRNAME@@/           author scripts (build/activation/experiments)
    #   ree/@@ARTIFACTS_DIRNAME@@/         sealed build outputs (experiment environment, sbom, ...)
    #   ree/@@UPSTREAM_DIRNAME@@/          acquired source layer (created by acquire-source)
    #   ree/@@WORKSPACE_DIRNAME@@/         clean view = upstream + overlay (created by materialize)
    set -eu

    HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
    REE="$HERE/ree"
    WS="$REE/@@WORKSPACE_DIRNAME@@"

    # --- generated registry -----------------------------------------------------
    @@HEADER@@

    experiments() {
      cat <<'__R2R_EXPERIMENTS__'
    @@EXPERIMENTS@@__R2R_EXPERIMENTS__
    }
    # ----------------------------------------------------------------------------

    say() { printf '%s\\n' "$*"; }
    die() { printf 'error: %s\\n' "$*" >&2; exit 1; }

    # Every script runs through the author's launch script, as on the author's
    # workbench. REE_LAUNCH=native runs them directly; REE_LAUNCH='<command>' launches them with that command
    # instead; REE_LAUNCH_OPTIONS reaches the author's launch script, which adds it to its launcher's options.
    launched() {
      case "${REE_LAUNCH:-}" in
        native) "$@" ;;
        "")
          [ -f "$LAUNCH_SCRIPT" ] || die "launch script not found in workspace: $LAUNCH_SCRIPT"
          sh "$LAUNCH_SCRIPT" "$@" ;;
        *) eval "$REE_LAUNCH" '"$@"' ;;
      esac
    }

    # How the next command is launched, as a prefix for the line that shows it.
    launch_prefix() {
      case "${REE_LAUNCH:-}" in
        native) ;;
        "") printf 'sh %s ' "$LAUNCH_SCRIPT" ;;
        *) printf '%s ' "$REE_LAUNCH" ;;
      esac
    }

    # Populate the upstream source layer: extract the bundled snapshot, else fetch
    # from the recorded origin and verify the SWHID. Delegated to the bundled
    # acquire script — the very same one the workbench ran at authoring time — so
    # the two cannot drift. Pass REPRODUCE_REFETCH=1 to force a fresh origin pull.
    do_acquire() {
      set --
      [ "${REPRODUCE_REFETCH:-0}" = "1" ] && set -- "$@" --refetch
      sh "$REE/@@ACQUIRE_SCRIPT_FILENAME@@" "$@"
    }

    # Re-restore the sealed experiment environment to its workspace path (a cheap copy). Returns
    # non-zero when no experiment environment was sealed in, so callers can fall back to building.
    restore_experiment_environment() {
      [ -n "$EXPERIMENT_ENVIRONMENT_WS_PATH" ] && [ -n "$EXPERIMENT_ENVIRONMENT_ARTIFACT" ] \\
        && [ -f "$REE/@@ARTIFACTS_DIRNAME@@/$EXPERIMENT_ENVIRONMENT_ARTIFACT" ] || return 1
      dest="$WS/$EXPERIMENT_ENVIRONMENT_WS_PATH"
      mkdir -p "$(dirname -- "$dest")"
      cp "$REE/@@ARTIFACTS_DIRNAME@@/$EXPERIMENT_ENVIRONMENT_ARTIFACT" "$dest"
    }

    # Assemble a clean workspace = upstream + overlay (overlay wins), then re-restore
    # the sealed experiment environment. The clear-and-merge is delegated to the bundled materialize
    # script — the very same one the workbench ran at authoring time — so the two
    # cannot drift. Acquire and the experiment environment restore stay here as orchestration.
    do_materialize() {
      do_acquire
      sh "$REE/@@MATERIALIZE_SCRIPT_FILENAME@@"
      restore_experiment_environment || true
    }

    # Set up the workspace only if it is not already materialized (non-destructive),
    # so running one verb after another does not silently reset state.
    ensure_workspace() {
      if [ ! -d "$WS" ] || [ -z "$(ls -A "$WS" 2>/dev/null)" ]; then
        do_materialize
      fi
    }

    # Reuse the sealed experiment environment when present; otherwise build it once.
    ensure_experiment_environment() {
      if restore_experiment_environment; then
        say "Reusing sealed experiment environment -> $EXPERIMENT_ENVIRONMENT_WS_PATH (build skipped)"
      else
        do_build
      fi
    }

    run_in_workspace() {
      script=$1
      [ -f "$WS/$script" ] || die "script not found in workspace: $script"
      say "\\$ $(launch_prefix)sh $script"
      ( cd "$WS" && launched sh "$script" )
    }

    # Run just a verify script from the workspace root (no run script). The
    # verify script is a plain author script with nothing injected into its
    # environment; its exit code is the verdict (0 = pass). It reads whatever it
    # checks straight from the workspace — so this re-checks a claim against the
    # outputs a previous run left there, without paying to re-run.
    run_verify_only() {
      verify=$1
      [ -f "$WS/$verify" ] || die "verify script not found in workspace: $verify"
      say "\\$ $(launch_prefix)sh $verify"
      if ( cd "$WS" && launched sh "$verify" ); then
        say "VERIFIED: pass"
      else
        vrc=$?
        say "VERIFIED: fail (verify exit $vrc)"
        return 1
      fi
    }

    require_activation() {
      [ -f "$WS/$ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT" ] \\
        || die "script not found in workspace: $ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT"
    }

    run_activated() {
      script=$1
      [ -f "$WS/$script" ] || die "script not found in workspace: $script"
      require_activation
      say "\\$ $(launch_prefix)sh $ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT sh $script"
      ( cd "$WS" && launched sh "$ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT" sh "$script" )
    }

    # The activation alone, around a command that does nothing: it enters the experiment
    # environment and hands over.
    run_activation() {
      require_activation
      say "\\$ $(launch_prefix)sh $ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT true"
      ( cd "$WS" && launched sh "$ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT" true )
    }

    # Run a run script inside the activated experiment environment, then its verify
    # script outside it.
    run_verified() {
      script=$1; verify=$2
      run_activated "$script"
      run_verify_only "$verify"
    }

    # The author's check that this machine offers what the scripts need, launched as every script is.
    do_check() {
      ensure_workspace
      say "== check-working-environment =="
      run_in_workspace "$CHECK_SCRIPT"
    }

    do_build() {
      ensure_workspace
      say "== build-experiment-environment =="
      run_in_workspace "$BUILD_EXPERIMENT_ENVIRONMENT_SCRIPT"
    }

    do_activate() {
      ensure_workspace; ensure_experiment_environment
      say "== activate-experiment-environment =="
      run_activation
    }

    do_experiment() {
      name=${1:-}
      [ -n "$name" ] || die "usage: $0 run-experiment <name>"
      line=$(experiments | while IFS='\t' read -r n s v; do
        if [ "$n" = "$name" ]; then printf '%s\t%s' "$s" "$v"; break; fi
      done)
      [ -n "$line" ] || die "no experiment named: $name (try '$0 list')"
      script=$(printf '%s' "$line" | cut -f1)
      verify=$(printf '%s' "$line" | cut -f2)
      ensure_workspace; ensure_experiment_environment
      say "== experiment: $name =="
      run_verified "$script" "$verify"
    }

    # Verify only: re-check an experiment's claim against the outputs a previous run
    # left in the workspace, without re-running. Needs the workspace populated but not
    # the experiment environment (the verify script only reads workspace files). Fails if
    # the outputs it expects are absent (never produced, or the workspace was reset since the run).
    do_verify() {
      name=${1:-}
      [ -n "$name" ] || die "usage: $0 verify <name>"
      ensure_workspace
      match=$(experiments | while IFS='\t' read -r n s v; do
        if [ "$n" = "$name" ]; then printf 'Y\t%s' "$v"; break; fi
      done)
      [ -n "$match" ] || die "no experiment named: $name (try '$0 list')"
      verify=$(printf '%s' "$match" | cut -f2)
      say "== verify: $name =="
      run_verify_only "$verify"
    }

    # One-click: acquire -> materialize -> check -> experiment environment -> activation -> every experiment.
    # Runs against a single materialized workspace (experiments are not isolated from
    # each other). Aborts on the first failure (set -e), including inside the loop.
    do_all() {
      do_materialize
      say "== check-working-environment =="
      run_in_workspace "$CHECK_SCRIPT"
      ensure_experiment_environment
      say "== activate-experiment-environment =="
      run_activation
      experiments | while IFS='\t' read -r n s v; do
        [ -n "$n" ] || continue
        say "== experiment: $n =="
        run_verified "$s" "$v"
      done
      say ""
      say "All steps completed."
    }

    do_list() {
      say "Reproduction commands:"
    @@LIST_LINES@@
      if experiments | grep -q .; then
        say ""
        say "Experiments:"
        experiments | while IFS='\t' read -r n s v; do
          [ -z "$n" ] && continue
          if [ -n "$v" ]; then
            say "  $n  ->  $s (verified by $v)"
          else
            say "  $n  ->  $s"
          fi
        done
      fi
      say ""
      say "Run everything end-to-end:      sh $0 all"
      say "Or one phase at a time, e.g.:    sh $0 run-experiment <name>"
      say "Re-check a claim without re-running: sh $0 verify <name>"
    }

    case "${1:-}" in
      "")            do_materialize; say ""; do_list ;;
      all|reproduce) do_all ;;
      verify)        shift; do_verify "${1:-}" ;;
    @@DISPATCH@@
      list)          ensure_workspace; do_list ;;
      -h|--help|help) do_list ;;
      *)             die "unknown command: $1 (try '$0 list')" ;;
    esac
""")


_REPRODUCING_MD = shell_text("""
    # Reproducing this REE

    This is a **repo2ree** Reproducible Execution Environment (REE). Sealed, it is
    self-contained: you can reproduce it on your own machine without installing
    repo2ree. Everything needed is in this archive.

    ## Prerequisites

    - A POSIX shell and `tar` (present on macOS/Linux; on Windows use WSL or Git
      Bash).
    - Whatever the author's scripts call into: a container engine such as Docker, a Python, or other
      tools on the machine; the check script says which. The activation test and every experiment run inside
      `.ree/activate_experiment_environment.sh` (for example its `docker run …`), so
      read `ree/@@OVERLAY_DIRNAME@@/` if you want to see exactly what will run.
    - Only if the source was **not** bundled: the fetch tool for its type (`git`,
      `curl`, `unzip`) and, optionally, the `swh` CLI to verify source identity
      against the recorded SWHID. Without `swh` the source is still fetched; it just
      cannot be cryptographically verified.

    ## Environment

    @@ENVIRONMENT@@

    ## Launch

    @@LAUNCH@@

    ## Layout

    ```
    run.sh                 one-click entrypoint (this is what you run)
    REPRODUCING.md         this file
    ree/ree.json           the sealed manifest (name, experiments, outputs, …)
    ree/@@SNAPSHOT_FILENAME@@    frozen upstream source (omitted for a sourceless seal)
    ree/@@OVERLAY_DIRNAME@@/           author scripts (build / activation / experiments)
    ree/@@ARTIFACTS_DIRNAME@@/         sealed build outputs (experiment environment image, SBOM, …)
    ree/@@WORKSPACE_DIRNAME@@/         created by run.sh: upstream + overlay merged
    ```

    ## Run it

    From the folder where you extracted this archive, the one-click path runs the
    whole REE end-to-end against a single workspace — acquire, materialize, experiment environment,
    activation, then every experiment in order:

    ```shell
    sh run.sh all        # reproduce everything end-to-end (one click)
    ```

    Or drive it one phase at a time:

    ```shell
    sh run.sh                                  # materialize a clean workspace and list commands
    sh run.sh acquire-source                   # extract/fetch the source (verify SWHID if able)
    sh run.sh materialize-workspace            # assemble a clean workspace = source + overlay
    sh run.sh build-experiment-environment     # build the experiment environment from the author's build script
    sh run.sh activate-experiment-environment  # enter the experiment environment and hand over
    sh run.sh run-experiment <name>            # run a named experiment and verify its result
    sh run.sh verify <name>                    # verify only, without re-running
    sh run.sh list                             # list commands again
    ```

    ## Verification

    An experiment may ship a *verify script* beside its run script (listed by
    `sh run.sh list`). After the run script finishes, `run.sh` executes the
    verify script from the workspace root, outside the experiment environment — a plain
    `sh` script with nothing injected into its environment — and reports
    `VERIFIED: pass` or `VERIFIED: fail`. Its exit code is the verdict
    (0 = pass), so the claimed result is checked on your machine, not just
    re-run. The verify script reads whatever it checks straight from the
    workspace (a run script that wants its stdout checked materializes it to a
    workspace file). Verify scripts are plain `sh` in `ree/@@OVERLAY_DIRNAME@@/`
    — read them to see exactly what is being claimed.

    To re-check a claim without re-running the experiment, use `sh run.sh verify
    <name>`: it runs only the verify
    script against the outputs the previous run left in the workspace. It fails
    if those outputs are absent — because the experiment hasn't run yet, or the
    workspace was reset since.

    `materialize-workspace` assembles `ree/@@WORKSPACE_DIRNAME@@/` from the acquired source with
    the author scripts overlaid on top, so each script runs from the workspace root
    exactly as it did when the REE was authored. It resets the workspace, so a
    re-run starts from a clean slate; the sealed experiment environment is re-restored from
    `ree/@@ARTIFACTS_DIRNAME@@/` (a copy, not a rebuild). When no experiment environment was sealed in,
    `build-experiment-environment` produces it.
""")
