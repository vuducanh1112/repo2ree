use std::io;

const PAGE: usize = 4096;
pub const LONGEST_PATH: usize = 4096;

fn read(pid: u32, address: u64, into: &mut [u8], until: Option<u8>) -> io::Result<usize> {
    assert!(!into.is_empty(), "a read has room to read into");
    let mut got = 0;
    while got < into.len() {
        let at = address.wrapping_add(got as u64);
        let page_left = PAGE - (at as usize % PAGE);
        let want = page_left.min(into.len() - got);
        assert!(
            want > 0 && want <= PAGE && got + want <= into.len(),
            "a read stays within one page and the buffer"
        );
        let local = libc::iovec {
            iov_base: into[got..].as_mut_ptr().cast(),
            iov_len: want,
        };
        let remote = libc::iovec {
            iov_base: at as *mut libc::c_void,
            iov_len: want,
        };
        let read = unsafe { libc::process_vm_readv(pid as libc::pid_t, &local, 1, &remote, 1, 0) };
        if read <= 0 {
            return if got > 0 {
                Ok(got)
            } else {
                Err(io::Error::last_os_error())
            };
        }
        let read = read as usize;
        assert!(read <= want, "the kernel read no more than asked");
        if let Some(byte) = until {
            if let Some(end) = into[got..got + read].iter().position(|seen| *seen == byte) {
                return Ok(got + end);
            }
        }
        got += read;
    }
    Ok(got)
}

pub fn string(pid: u32, address: u64, buffer: &mut [u8; LONGEST_PATH]) -> io::Result<&[u8]> {
    if address == 0 {
        return Err(io::Error::from(io::ErrorKind::InvalidInput));
    }
    let length = read(pid, address, buffer, Some(0))?;
    assert!(length <= LONGEST_PATH);
    let string = &buffer[..length];
    assert!(!string.contains(&0), "a string ends before its NUL");
    Ok(string)
}

pub fn word(pid: u32, address: u64) -> io::Result<u64> {
    let mut bytes = [0u8; 8];
    if read(pid, address, &mut bytes, None)? != bytes.len() {
        return Err(io::Error::from(io::ErrorKind::UnexpectedEof));
    }
    Ok(u64::from_ne_bytes(bytes))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    #[should_panic(expected = "a read has room to read into")]
    fn a_read_into_nothing_breaks_a_contract() {
        let _ = read(std::process::id(), 1, &mut [], None);
    }

    #[test]
    fn reads_a_string_from_this_process_across_a_page_boundary() {
        let mut memory = vec![b'a'; PAGE * 3];
        let start = PAGE - (memory.as_ptr() as usize % PAGE) + PAGE - 3;
        memory[start..start + 6].copy_from_slice(b"/etc/x");
        memory[start + 6] = 0;
        let mut buffer = [0u8; LONGEST_PATH];
        let address = memory[start..].as_ptr() as u64;
        let read = string(std::process::id(), address, &mut buffer).expect("readable");
        assert_eq!(read, b"/etc/x");
        assert_eq!(
            word(std::process::id(), address).expect("readable").to_ne_bytes()[..6],
            *b"/etc/x"
        );
    }
}
