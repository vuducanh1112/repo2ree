use std::io;
use std::mem::size_of;
use std::os::fd::{FromRawFd, OwnedFd, RawFd};

use crate::calls::{AUDIT_ARCH, CALLS};

const SECCOMP_SET_MODE_FILTER: libc::c_ulong = 1;
const SECCOMP_GET_NOTIF_SIZES: libc::c_ulong = 3;
const SECCOMP_FILTER_FLAG_NEW_LISTENER: libc::c_ulong = 1 << 3;
const SECCOMP_RET_ALLOW: u32 = 0x7fff_0000;
const SECCOMP_RET_USER_NOTIF: u32 = 0x7fc0_0000;
const SECCOMP_USER_NOTIF_FLAG_CONTINUE: u32 = 1;
const SECCOMP_USER_NOTIF_FD_SYNC_WAKE_UP: u64 = 1;

const BPF_LD_W_ABS: u16 = 0x20;
const BPF_JMP_JEQ_K: u16 = 0x05 | 0x10;
#[cfg(target_arch = "x86_64")]
const BPF_JMP_JGE_K: u16 = 0x05 | 0x30;
const BPF_RET_K: u16 = 0x06;
const OFFSET_NR: u32 = 0;
const OFFSET_ARCH: u32 = 4;

#[repr(C)]
#[derive(Clone, Copy, Debug, Default)]
pub struct Notification {
    pub id: u64,
    pub pid: u32,
    pub flags: u32,
    pub nr: i32,
    pub arch: u32,
    pub instruction_pointer: u64,
    pub args: [u64; 6],
}

#[repr(C)]
struct Response {
    id: u64,
    val: i64,
    error: i32,
    flags: u32,
}

#[repr(C)]
#[derive(Default)]
struct Sizes {
    notification: u16,
    response: u16,
    data: u16,
}

const _: () = assert!(size_of::<Notification>() == 80, "struct seccomp_notif is 80 bytes");
const _: () = assert!(size_of::<Response>() == 24, "struct seccomp_notif_resp is 24 bytes");

const fn ioctl_number(direction: u64, number: u64, size: usize) -> u64 {
    (direction << 30) | ((size as u64) << 16) | ((b'!' as u64) << 8) | number
}
const READ_WRITE: u64 = 3;
const WRITE: u64 = 1;
const NOTIF_RECV: u64 = ioctl_number(READ_WRITE, 0, size_of::<Notification>());
const NOTIF_SEND: u64 = ioctl_number(READ_WRITE, 1, size_of::<Response>());
const NOTIF_SET_FLAGS: u64 = ioctl_number(WRITE, 4, size_of::<u64>());

fn statement(code: u16, k: u32) -> libc::sock_filter {
    libc::sock_filter { code, jt: 0, jf: 0, k }
}

fn jump(code: u16, k: u32, jt: u8, jf: u8) -> libc::sock_filter {
    libc::sock_filter { code, jt, jf, k }
}

pub fn program() -> Vec<libc::sock_filter> {
    let mut program = vec![
        statement(BPF_LD_W_ABS, OFFSET_ARCH),
        jump(BPF_JMP_JEQ_K, AUDIT_ARCH, 1, 0),
        statement(BPF_RET_K, SECCOMP_RET_ALLOW),
        statement(BPF_LD_W_ABS, OFFSET_NR),
    ];
    #[cfg(target_arch = "x86_64")]
    {
        program.push(jump(BPF_JMP_JGE_K, crate::calls::X32_SYSCALL_BIT, 0, 1));
        program.push(statement(BPF_RET_K, SECCOMP_RET_ALLOW));
    }
    for call in CALLS {
        program.push(jump(BPF_JMP_JEQ_K, call.number as u32, 0, 1));
        program.push(statement(BPF_RET_K, SECCOMP_RET_USER_NOTIF));
    }
    program.push(statement(BPF_RET_K, SECCOMP_RET_ALLOW));
    assert!(program.len() < 256, "a filter jump reaches at most 255 instructions");
    assert!(
        program[0].code == BPF_LD_W_ABS && program[0].k == OFFSET_ARCH,
        "the filter checks the architecture first"
    );
    assert!(
        program[program.len() - 1].k == SECCOMP_RET_ALLOW,
        "the filter allows what it does not name"
    );
    program
}

pub fn install() -> io::Result<OwnedFd> {
    let mut filter = program();
    let program = libc::sock_fprog {
        len: filter.len() as u16,
        filter: filter.as_mut_ptr(),
    };
    unsafe {
        if libc::prctl(libc::PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0 {
            return Err(io::Error::last_os_error());
        }
        let listener = libc::syscall(
            libc::SYS_seccomp,
            SECCOMP_SET_MODE_FILTER,
            SECCOMP_FILTER_FLAG_NEW_LISTENER,
            &program as *const libc::sock_fprog,
        );
        if listener < 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(OwnedFd::from_raw_fd(listener as RawFd))
    }
}

pub struct Listener {
    fd: RawFd,
    buffer: Vec<u64>,
}

impl Listener {
    pub fn new(fd: RawFd) -> Self {
        let mut sizes = Sizes::default();
        let known = unsafe { libc::syscall(libc::SYS_seccomp, SECCOMP_GET_NOTIF_SIZES, 0, &mut sizes as *mut Sizes) };
        let kernel = if known == 0 { usize::from(sizes.notification) } else { 0 };
        let words = kernel.max(size_of::<Notification>()).div_ceil(8);
        let listener = Listener {
            fd,
            buffer: vec![0; words],
        };
        assert!(listener.buffer.len() * 8 >= size_of::<Notification>().max(kernel));
        listener
    }

    pub fn wake_synchronously(&self) -> bool {
        unsafe { libc::ioctl(self.fd, NOTIF_SET_FLAGS as _, SECCOMP_USER_NOTIF_FD_SYNC_WAKE_UP) == 0 }
    }

    pub fn receive(&mut self) -> Option<Notification> {
        self.buffer.fill(0);
        let received = unsafe { libc::ioctl(self.fd, NOTIF_RECV as _, self.buffer.as_mut_ptr()) };
        if received != 0 {
            return None;
        }
        Some(unsafe { *(self.buffer.as_ptr() as *const Notification) })
    }

    pub fn proceed(&self, id: u64) {
        let response = Response {
            id,
            val: 0,
            error: 0,
            flags: SECCOMP_USER_NOTIF_FLAG_CONTINUE,
        };
        unsafe {
            libc::ioctl(self.fd, NOTIF_SEND as _, &response as *const Response);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_ioctl_numbers_are_the_kernels() {
        assert_eq!(size_of::<Notification>(), 80);
        assert_eq!(size_of::<Response>(), 24);
        assert_eq!(NOTIF_RECV, 0xC050_2100);
        assert_eq!(NOTIF_SEND, 0xC018_2101);
        assert_eq!(NOTIF_SET_FLAGS, 0x4008_2104);
    }

    #[test]
    fn the_filter_notifies_on_every_recorded_call_and_ends_by_allowing() {
        let program = program();
        let notifying = program
            .iter()
            .filter(|line| line.code == BPF_RET_K && line.k == SECCOMP_RET_USER_NOTIF);
        assert_eq!(notifying.count(), CALLS.len());
        let last = program.last().expect("a program");
        assert_eq!((last.code, last.k), (BPF_RET_K, SECCOMP_RET_ALLOW));
        assert!(program.len() < 256, "a jump reaches at most 255 lines");
    }
}
