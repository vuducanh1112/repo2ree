use std::ffi::{CString, OsString};
use std::fs::File;
use std::io::{self, BufWriter};
use std::os::fd::{AsRawFd, OwnedFd};
use std::os::unix::ffi::OsStrExt;
use std::panic::{self, AssertUnwindSafe};
use std::process::ExitCode;
use std::sync::atomic::{AtomicI32, Ordering};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use crate::calls::{self, Flags, AUDIT_ARCH};
use crate::handover;
use crate::memory::{self, LONGEST_PATH};
use crate::record::Record;
use crate::seccomp::{self, Listener, Notification};

const PASSED_ON: [libc::c_int; 7] = [
    libc::SIGTERM,
    libc::SIGINT,
    libc::SIGHUP,
    libc::SIGQUIT,
    libc::SIGUSR1,
    libc::SIGUSR2,
    libc::SIGALRM,
];
static CHILD: AtomicI32 = AtomicI32::new(0);
static BROKEN: Mutex<Option<String>> = Mutex::new(None);
const IDLE: libc::c_int = 1000;

extern "C" fn pass_on(signal: libc::c_int) {
    let child = CHILD.load(Ordering::Relaxed);
    if child > 0 {
        unsafe {
            libc::kill(child, signal);
        }
    }
}

extern "C" fn wake(_: libc::c_int) {}

fn handle(signal: libc::c_int, handler: extern "C" fn(libc::c_int)) {
    unsafe {
        let mut action: libc::sigaction = std::mem::zeroed();
        action.sa_sigaction = handler as usize;
        libc::sigemptyset(&mut action.sa_mask);
        libc::sigaction(signal, &action, std::ptr::null_mut());
    }
}

#[derive(Clone, Copy)]
enum Ended {
    Exited(u8),
    Killed(libc::c_int),
}

fn reaped(child: libc::pid_t, block: bool) -> Option<Ended> {
    let mut status = 0;
    loop {
        let waited = unsafe { libc::waitpid(child, &mut status, if block { 0 } else { libc::WNOHANG }) };
        if waited == child {
            assert!(
                libc::WIFEXITED(status) || libc::WIFSIGNALED(status),
                "a reaped child exited or was killed"
            );
            return Some(if libc::WIFSIGNALED(status) {
                Ended::Killed(libc::WTERMSIG(status))
            } else {
                Ended::Exited(libc::WEXITSTATUS(status) as u8)
            });
        }
        if waited < 0 && io::Error::last_os_error().raw_os_error() == Some(libc::EINTR) {
            continue;
        }
        return None;
    }
}

fn arguments(command: &[OsString]) -> Option<Vec<CString>> {
    command
        .iter()
        .map(|argument| CString::new(argument.as_bytes()).ok())
        .collect()
}

fn become_command(command: &[CString]) -> ! {
    let mut pointers: Vec<*const libc::c_char> = command.iter().map(|argument| argument.as_ptr()).collect();
    pointers.push(std::ptr::null());
    unsafe {
        libc::execvp(pointers[0], pointers.as_ptr());
    }
    let error = io::Error::last_os_error();
    eprintln!("ree-file-access-recorder: {}: {error}", command[0].to_string_lossy());
    let code = if error.kind() == io::ErrorKind::NotFound {
        127
    } else {
        126
    };
    unsafe { libc::_exit(code) }
}

fn fork() -> io::Result<libc::pid_t> {
    let child = unsafe { libc::fork() };
    if child < 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(child)
}

fn exit_as(ended: Ended) -> ExitCode {
    match ended {
        Ended::Exited(code) => ExitCode::from(code),
        Ended::Killed(signal) => {
            assert!(
                (1..=64).contains(&signal),
                "a process is killed by a signal that exists"
            );
            unsafe {
                libc::signal(signal, libc::SIG_DFL);
                libc::raise(signal);
            }
            ExitCode::from(128u8.wrapping_add(signal as u8))
        }
    }
}

pub fn record(output: &OsString, command: &[OsString]) -> ExitCode {
    let Some(command) = arguments(command) else {
        eprintln!("ree-file-access-recorder: an argument holds a NUL byte");
        return ExitCode::from(2);
    };
    let Ok(file) = File::create(output) else {
        become_command(&command);
    };
    let mut record = Record::new(BufWriter::with_capacity(1 << 20, file));
    let (listening, installing) = match handover::pair() {
        Ok(ends) => ends,
        Err(error) => {
            record.unrecorded(&format!("no socket to hand the listener over: {error}"));
            let _ = record.finish();
            become_command(&command);
        }
    };
    let child = match fork() {
        Ok(0) => {
            drop(listening);
            let listener = seccomp::install();
            handover::send(&installing, listener.as_ref());
            drop(listener);
            drop(installing);
            become_command(&command);
        }
        Ok(child) => {
            assert!(child > 0, "the parent knows its child");
            child
        }
        Err(error) => {
            record.unrecorded(&format!("the recorder could not fork: {error}"));
            let _ = record.finish();
            become_command(&command);
        }
    };
    drop(installing);
    CHILD.store(child, Ordering::Relaxed);
    for signal in PASSED_ON {
        handle(signal, pass_on);
    }
    handle(libc::SIGCHLD, wake);
    keep_broken_contracts();
    let ended = match handover::receive(&listening) {
        Ok(listener) => match panic::catch_unwind(AssertUnwindSafe(|| listen(&listener, child, &mut record))) {
            Ok(ended) => ended,
            Err(_) => {
                record.unrecorded(&stopped());
                pass_through(&listener, child)
            }
        },
        Err(detail) => {
            record.unrecorded(&detail);
            None
        }
    };
    drop(listening);
    let ended = ended.or_else(|| reaped(child, true));
    let _ = record.finish();
    ended.map_or(ExitCode::FAILURE, exit_as)
}

fn keep_broken_contracts() {
    panic::set_hook(Box::new(|broken| {
        if let Ok(mut kept) = BROKEN.lock() {
            kept.get_or_insert_with(|| broken.to_string());
        }
    }));
}

fn stopped() -> String {
    let broken = BROKEN.lock().ok().and_then(|kept| kept.clone());
    format!(
        "the recorder broke a contract of its own and stopped recording: {}",
        broken.unwrap_or_else(|| "it did not say which".to_owned())
    )
}

fn pass_through(listener: &OwnedFd, child: libc::pid_t) -> Option<Ended> {
    let mut listening = Listener::new(listener.as_raw_fd());
    let mut ended = None;
    loop {
        let mut waiting = libc::pollfd {
            fd: listener.as_raw_fd(),
            events: libc::POLLIN,
            revents: 0,
        };
        let ready = unsafe { libc::poll(&mut waiting, 1, IDLE) };
        if ended.is_none() {
            ended = reaped(child, false);
        }
        if ready < 0 && io::Error::last_os_error().raw_os_error() != Some(libc::EINTR) {
            return ended;
        }
        if ready > 0 && waiting.revents & libc::POLLIN != 0 {
            if let Some(notification) = listening.receive() {
                listening.proceed(notification.id);
            }
        } else if ready > 0 {
            return ended;
        }
    }
}

fn listen<W: io::Write>(listener: &OwnedFd, child: libc::pid_t, record: &mut Record<W>) -> Option<Ended> {
    let mut listening = Listener::new(listener.as_raw_fd());
    listening.wake_synchronously();
    let mut recording = true;
    let mut ended = None;
    let mut path = [0u8; LONGEST_PATH];
    let mut to = [0u8; LONGEST_PATH];
    loop {
        let mut waiting = libc::pollfd {
            fd: listener.as_raw_fd(),
            events: libc::POLLIN,
            revents: 0,
        };
        let ready = unsafe { libc::poll(&mut waiting, 1, if record.pending() { 0 } else { IDLE }) };
        if ended.is_none() {
            ended = reaped(child, false);
        }
        if ready < 0 {
            if io::Error::last_os_error().raw_os_error() == Some(libc::EINTR) {
                continue;
            }
            return ended;
        }
        if ready == 0 {
            record.flush();
            continue;
        }
        if waiting.revents & libc::POLLIN != 0 {
            if let Some(notification) = listening.receive() {
                if recording {
                    let noted =
                        panic::catch_unwind(AssertUnwindSafe(|| note(&notification, record, &mut path, &mut to)));
                    if noted.is_err() {
                        recording = false;
                        record.unrecorded(&stopped());
                    }
                }
                listening.proceed(notification.id);
            }
            continue;
        }
        return ended;
    }
}

fn note<W: io::Write>(
    notification: &Notification,
    record: &mut Record<W>,
    path: &mut [u8; LONGEST_PATH],
    to: &mut [u8; LONGEST_PATH],
) {
    assert_eq!(
        notification.arch, AUDIT_ARCH,
        "the filter notifies only of this architecture's calls"
    );
    let call = calls::by_number(notification.nr);
    assert!(call.is_some(), "the filter notifies only of calls the recorder knows");
    let Some(call) = call else { return };
    let pid = notification.pid;
    assert!(pid > 0, "a notification names the process that called");
    let named = match memory::string(pid, notification.args[call.path], path) {
        Ok(named) if !named.is_empty() => named,
        _ => return,
    };
    #[cfg(feature = "broken-contract")]
    assert!(named != b"/broken-contract", "a test breaks a contract on purpose");
    let renamed = match call.to {
        Some(argument) => match memory::string(pid, notification.args[argument], to) {
            Ok(renamed) => Some(renamed),
            Err(_) => return,
        },
        None => None,
    };
    let flags = match call.flags {
        Flags::None => None,
        Flags::Argument(argument) => Some(notification.args[argument]),
        Flags::OpenHow(argument) => memory::word(pid, notification.args[argument]).ok(),
    };
    let found = match flags {
        Some(flags) if flags & O_CREAT == 0 => {
            let directory = call.directory.map(|argument| notification.args[argument] as i32);
            Some(seen_by(pid, directory, named))
        }
        _ => None,
    };
    record.access(call.name, named, renamed, flags, found);
}

const O_CREAT: u64 = 0o100;

fn seen_by(pid: u32, directory: Option<i32>, path: &[u8]) -> bool {
    assert!(!path.is_empty(), "an empty path names nothing to look for");
    let mut seen = match (path.first(), directory) {
        (Some(b'/'), _) => format!("/proc/{pid}/root").into_bytes(),
        (_, Some(directory)) if directory != libc::AT_FDCWD => format!("/proc/{pid}/fd/{directory}/").into_bytes(),
        _ => format!("/proc/{pid}/cwd/").into_bytes(),
    };
    seen.extend_from_slice(path);
    match std::fs::metadata(std::ffi::OsStr::from_bytes(&seen)) {
        Ok(_) => true,
        Err(error) => error.kind() != io::ErrorKind::NotFound,
    }
}

const PROBE_LIMIT: Duration = Duration::from_secs(5);

pub fn probe() -> Result<(), String> {
    let (listening, installing) = handover::pair().map_err(|error| format!("no socket pair: {error}"))?;
    let child = match fork().map_err(|error| format!("could not fork: {error}"))? {
        0 => {
            drop(listening);
            let listener = seccomp::install();
            handover::send(&installing, listener.as_ref());
            let opened = listener.is_ok() && {
                drop(listener);
                let fd = unsafe { libc::open(c"/".as_ptr(), libc::O_RDONLY | libc::O_CLOEXEC) };
                fd >= 0 && unsafe { libc::close(fd) } == 0
            };
            unsafe { libc::_exit(if opened { 0 } else { 1 }) }
        }
        child => child,
    };
    drop(installing);
    let outcome = probed(&listening, child);
    if outcome.is_err() {
        unsafe {
            libc::kill(child, libc::SIGKILL);
        }
    }
    reaped(child, true);
    outcome
}

fn probed(listening: &OwnedFd, child: libc::pid_t) -> Result<(), String> {
    let listener = handover::receive(listening)?;
    let mut listening = Listener::new(listener.as_raw_fd());
    let deadline = Instant::now() + PROBE_LIMIT;
    let (mut heard, mut ended) = (false, None);
    while Instant::now() < deadline {
        let mut waiting = libc::pollfd {
            fd: listener.as_raw_fd(),
            events: libc::POLLIN,
            revents: 0,
        };
        let ready = unsafe { libc::poll(&mut waiting, 1, 100) };
        if ended.is_none() {
            ended = reaped(child, false);
        }
        if ready > 0 && waiting.revents & libc::POLLIN != 0 {
            if let Some(notification) = listening.receive() {
                heard = true;
                listening.proceed(notification.id);
            }
        } else if ready > 0 {
            return match ended.or_else(|| reaped(child, true)) {
                Some(Ended::Exited(0)) if heard => Ok(()),
                Some(Ended::Exited(0)) => Err("the filter was installed but notified of nothing".to_owned()),
                _ => Err("the kernel did not let a recorded call go on (that needs Linux 5.5)".to_owned()),
            };
        }
    }
    Err(match ended {
        Some(_) => "the kernel did not say when the recorded processes were gone (that needs Linux 5.8)",
        None => "the kernel did not let a recorded call go on (that needs Linux 5.5)",
    }
    .to_owned())
}
