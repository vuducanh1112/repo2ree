mod calls;
mod handover;
mod memory;
mod record;
mod seccomp;
mod supervise;

use std::ffi::OsString;
use std::process::ExitCode;

const USAGE: &str =
    "usage: ree-file-access-recorder --output RECORD -- COMMAND [ARGUMENT...]\n       ree-file-access-recorder --probe";

enum Asked {
    Record { output: OsString, command: Vec<OsString> },
    Probe,
}

fn asked(mut arguments: impl Iterator<Item = OsString>) -> Option<Asked> {
    let first = arguments.next()?;
    if first == "--probe" {
        return arguments.next().is_none().then_some(Asked::Probe);
    }
    if first != "--output" {
        return None;
    }
    let output = arguments.next()?;
    if arguments.next()? != "--" {
        return None;
    }
    let command: Vec<OsString> = arguments.collect();
    (!command.is_empty()).then_some(Asked::Record { output, command })
}

fn main() -> ExitCode {
    match asked(std::env::args_os().skip(1)) {
        Some(Asked::Record { output, command }) => supervise::record(&output, &command),
        Some(Asked::Probe) => match supervise::probe() {
            Ok(()) => ExitCode::SUCCESS,
            Err(why) => {
                eprintln!("{why}");
                ExitCode::FAILURE
            }
        },
        None => {
            eprintln!("{USAGE}");
            ExitCode::from(2)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn read(words: &[&str]) -> Option<Asked> {
        asked(words.iter().map(OsString::from))
    }

    #[test]
    fn reads_what_it_is_asked() {
        assert!(matches!(read(&["--probe"]), Some(Asked::Probe)));
        assert!(read(&["--probe", "extra"]).is_none());
        let Some(Asked::Record { output, command }) = read(&["--output", "r", "--", "sh", "-c", "true"]) else {
            panic!("a recording");
        };
        assert_eq!(output, "r");
        assert_eq!(command, ["sh", "-c", "true"]);
        assert!(read(&["--output", "r", "--"]).is_none());
        assert!(read(&["--output", "r", "sh"]).is_none());
        assert!(read(&[]).is_none());
    }
}
