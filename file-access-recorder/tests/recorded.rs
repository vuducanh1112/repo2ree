use std::path::{Path, PathBuf};
use std::process::{Command, Output};

const RECORDER: &str = env!("CARGO_BIN_EXE_ree-file-access-recorder");

fn scratch(name: &str) -> PathBuf {
    let directory = std::env::temp_dir().join(format!("file-access-recorder-{name}-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&directory);
    std::fs::create_dir_all(&directory).expect("a scratch directory");
    directory
}

fn recorded(directory: &Path, script: &str) -> (Output, Vec<String>) {
    let record = directory.join("record.jsonl");
    let output = Command::new(RECORDER)
        .arg("--output")
        .arg(&record)
        .args(["--", "sh", "-c", script])
        .current_dir(directory)
        .output()
        .expect("the recorder runs");
    let lines = std::fs::read_to_string(&record)
        .expect("a record")
        .lines()
        .map(str::to_owned)
        .collect();
    (output, lines)
}

fn probe_passes() -> bool {
    let probed = Command::new(RECORDER).arg("--probe").output().expect("the probe runs");
    if !probed.status.success() {
        eprintln!(
            "skipped, this kernel does not let the recorder record: {}",
            String::from_utf8_lossy(&probed.stderr)
        );
    }
    probed.status.success()
}

#[test]
fn records_what_the_command_and_its_children_opened_once_with_how_often() {
    if !probe_passes() {
        return;
    }
    let directory = scratch("children");
    std::fs::write(directory.join("data.txt"), "x\n").expect("written");
    let (output, lines) = recorded(
        &directory,
        "for i in 1 2 3; do read x < data.txt; done; cat data.txt > copy.txt; mv copy.txt moved.txt; rm moved.txt; mkdir -p out",
    );

    assert!(output.status.success(), "{output:?}");
    let data: Vec<_> = lines
        .iter()
        .enumerate()
        .filter(|(_, line)| line.contains("\"path\":\"data.txt\""))
        .collect();
    assert!(!data.is_empty(), "{lines:#?}");
    let opened_by_shell = data
        .iter()
        .find(|(index, _)| {
            lines
                .iter()
                .any(|line| line.starts_with(&format!("{{\"event\":\"repeated\",\"line\":{index},")))
        })
        .expect("the shell's three reads of data.txt come as one line and a repeat count");
    assert!(
        opened_by_shell.1.starts_with("{\"event\":\"access\",\"call\":\"open"),
        "{lines:#?}"
    );
    assert!(lines
        .iter()
        .any(|line| line.contains("\"path\":\"copy.txt\"") && line.contains("\"to\":\"moved.txt\"")));
    assert!(lines
        .iter()
        .any(|line| line.contains("\"path\":\"moved.txt\"") && line.contains("unlink")));
    assert!(lines
        .iter()
        .any(|line| line.contains("\"path\":\"out\"") && line.contains("mkdir")));
}

#[test]
fn exits_as_the_command_did_and_leaves_it_its_output() {
    if !probe_passes() {
        return;
    }
    let directory = scratch("exit");
    let (output, _) = recorded(&directory, "echo out; echo err >&2; exit 7");

    assert_eq!(output.status.code(), Some(7));
    assert_eq!(output.stdout, b"out\n");
    assert_eq!(output.stderr, b"err\n");
}

#[test]
fn a_command_ended_by_a_signal_ends_the_recorder_by_the_same_signal() {
    if !probe_passes() {
        return;
    }
    use std::os::unix::process::ExitStatusExt;
    let directory = scratch("signal");
    let (output, _) = recorded(&directory, "kill -TERM $$");

    assert_eq!(output.status.signal(), Some(15), "{output:?}");
}

#[test]
fn a_command_that_does_not_exist_fails_as_a_shell_would_say() {
    let directory = scratch("missing");
    let record = directory.join("record.jsonl");
    let output = Command::new(RECORDER)
        .arg("--output")
        .arg(&record)
        .args(["--", "no-such-command-anywhere"])
        .output()
        .expect("the recorder runs");

    assert_eq!(output.status.code(), Some(127));
}

#[test]
fn asked_wrongly_it_says_how_to_ask() {
    let output = Command::new(RECORDER)
        .arg("--nonsense")
        .output()
        .expect("the recorder runs");

    assert_eq!(output.status.code(), Some(2));
    assert!(String::from_utf8_lossy(&output.stderr).contains("usage"));
}

#[test]
fn an_open_of_a_path_that_is_not_there_is_marked_not_found() {
    if !probe_passes() {
        return;
    }
    let directory = scratch("found");
    std::fs::create_dir(directory.join("in")).expect("a directory");
    std::fs::write(directory.join("in/here.txt"), "x\n").expect("written");
    let (output, lines) = recorded(
        &directory,
        "cat missing.txt 2>/dev/null; cat \"\" 2>/dev/null; cd in && cat here.txt > /dev/null && cat \"$PWD/here.txt\" > /dev/null",
    );

    assert!(output.status.success(), "{output:?}");
    let line = |path: &str| {
        lines
            .iter()
            .find(|line| line.contains(&format!("\"path\":\"{path}\"")))
            .unwrap_or_else(|| panic!("{path} in {lines:#?}"))
            .clone()
    };
    assert!(line("missing.txt").contains("\"found\":false"));
    assert!(
        !lines.iter().any(|line| line.contains("\"path\":\"\"")),
        "a call naming no path reaches nothing: {lines:#?}"
    );
    assert!(line("here.txt").contains("\"found\":true"));
    let absolute = format!("{}/in/here.txt", directory.canonicalize().expect("canonical").display());
    assert!(line(&absolute).contains("\"found\":true"), "{lines:#?}");
}

#[cfg(feature = "broken-contract")]
#[test]
fn a_broken_contract_stops_the_recording_but_never_the_command() {
    if !probe_passes() {
        return;
    }
    let directory = scratch("broken");
    std::fs::write(directory.join("data.txt"), "kept\n").expect("written");
    let (output, lines) = recorded(
        &directory,
        "cat /broken-contract 2>/dev/null; cat data.txt; cat data.txt > copy.txt; echo done",
    );

    assert!(output.status.success(), "{output:?}");
    assert_eq!(output.stdout, b"kept\ndone\n");
    assert!(
        output.stderr.is_empty(),
        "the script's stderr stays the script's: {output:?}"
    );
    assert!(directory.join("copy.txt").is_file());
    let stopped = lines
        .iter()
        .position(|line| line.starts_with("{\"event\":\"unrecorded\""))
        .unwrap_or_else(|| panic!("the record says it stopped: {lines:#?}"));
    assert!(
        lines[stopped].contains("a test breaks a contract on purpose"),
        "{}",
        lines[stopped]
    );
    assert!(
        !lines[stopped..].iter().any(|line| line.contains("copy.txt")),
        "nothing is recorded after a broken contract: {lines:#?}"
    );
}
