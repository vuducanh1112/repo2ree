#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub struct Call {
    pub name: &'static str,
    pub number: i64,
    pub path: usize,
    pub directory: Option<usize>,
    pub to: Option<usize>,
    pub flags: Flags,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Flags {
    None,
    Argument(usize),
    OpenHow(usize),
}

const fn call(name: &'static str, number: i64, path: usize, to: Option<usize>, flags: Flags) -> Call {
    Call {
        name,
        number,
        path,
        directory: if path > 0 { Some(0) } else { None },
        to,
        flags,
    }
}

#[cfg(target_arch = "x86_64")]
pub const AUDIT_ARCH: u32 = 0xC000_003E;
#[cfg(target_arch = "aarch64")]
pub const AUDIT_ARCH: u32 = 0xC000_00B7;

#[cfg(target_arch = "x86_64")]
pub const X32_SYSCALL_BIT: u32 = 0x4000_0000;

pub const CALLS: &[Call] = &[
    call("openat", libc::SYS_openat, 1, None, Flags::Argument(2)),
    call("openat2", libc::SYS_openat2, 1, None, Flags::OpenHow(2)),
    call("renameat", libc::SYS_renameat, 1, Some(3), Flags::None),
    call("renameat2", libc::SYS_renameat2, 1, Some(3), Flags::None),
    call("unlinkat", libc::SYS_unlinkat, 1, None, Flags::None),
    call("mkdirat", libc::SYS_mkdirat, 1, None, Flags::None),
    call("truncate", libc::SYS_truncate, 0, None, Flags::None),
    #[cfg(target_arch = "x86_64")]
    call("open", libc::SYS_open, 0, None, Flags::Argument(1)),
    #[cfg(target_arch = "x86_64")]
    call("creat", libc::SYS_creat, 0, None, Flags::None),
    #[cfg(target_arch = "x86_64")]
    call("rename", libc::SYS_rename, 0, Some(1), Flags::None),
    #[cfg(target_arch = "x86_64")]
    call("unlink", libc::SYS_unlink, 0, None, Flags::None),
    #[cfg(target_arch = "x86_64")]
    call("mkdir", libc::SYS_mkdir, 0, None, Flags::None),
];

const ARGUMENTS: usize = 6;

const fn argument(index: Option<usize>) -> bool {
    match index {
        Some(index) => index < ARGUMENTS,
        None => true,
    }
}

const fn well_formed(calls: &[Call]) -> bool {
    let mut index = 0;
    while index < calls.len() {
        let call = calls[index];
        let flags = match call.flags {
            Flags::None => None,
            Flags::Argument(argument) | Flags::OpenHow(argument) => Some(argument),
        };
        if call.name.is_empty() || call.number < 0 || call.number > u32::MAX as i64 {
            return false;
        }
        if !(call.path < ARGUMENTS && argument(call.to) && argument(call.directory) && argument(flags)) {
            return false;
        }
        let mut other = index + 1;
        while other < calls.len() {
            if calls[other].number == call.number
                || calls[other].name.len() == call.name.len() && {
                    let (one, two) = (call.name.as_bytes(), calls[other].name.as_bytes());
                    let mut at = 0;
                    while at < one.len() && one[at] == two[at] {
                        at += 1;
                    }
                    at == one.len()
                }
            {
                return false;
            }
            other += 1;
        }
        index += 1;
    }
    true
}

const _: () = assert!(
    well_formed(CALLS),
    "every call has a name and number of its own, and names arguments a call has"
);

pub fn by_number(number: i32) -> Option<&'static Call> {
    let found = CALLS.iter().find(|call| call.number == i64::from(number));
    debug_assert!(found.is_none_or(|call| call.number == i64::from(number)));
    found
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_call_has_its_own_number_and_name() {
        for (index, one) in CALLS.iter().enumerate() {
            for other in &CALLS[index + 1..] {
                assert_ne!(one.number, other.number, "{} and {}", one.name, other.name);
                assert_ne!(one.name, other.name);
            }
        }
        assert_eq!(by_number(libc::SYS_openat as i32).map(|call| call.name), Some("openat"));
        assert_eq!(by_number(libc::SYS_read as i32), None);
    }
}
