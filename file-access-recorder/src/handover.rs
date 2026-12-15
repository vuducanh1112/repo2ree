use std::io;
use std::mem::size_of;
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd, RawFd};

pub fn pair() -> io::Result<(OwnedFd, OwnedFd)> {
    let mut ends = [0 as RawFd; 2];
    if unsafe {
        libc::socketpair(
            libc::AF_UNIX,
            libc::SOCK_STREAM | libc::SOCK_CLOEXEC,
            0,
            ends.as_mut_ptr(),
        )
    } != 0
    {
        return Err(io::Error::last_os_error());
    }
    Ok(unsafe { (OwnedFd::from_raw_fd(ends[0]), OwnedFd::from_raw_fd(ends[1])) })
}

const SPACE: usize = 64;

pub fn send(socket: &OwnedFd, listener: Result<&OwnedFd, &io::Error>) {
    let refusal;
    let (payload, descriptor) = match listener {
        Ok(listener) => (&b"ok"[..], Some(listener.as_raw_fd())),
        Err(error) => {
            refusal = format!("seccomp refused the filter: {error}");
            (refusal.as_bytes(), None)
        }
    };
    let mut control = [0u8; SPACE];
    let mut io = libc::iovec {
        iov_base: payload.as_ptr() as *mut libc::c_void,
        iov_len: payload.len(),
    };
    let mut message: libc::msghdr = unsafe { std::mem::zeroed() };
    message.msg_iov = &mut io;
    message.msg_iovlen = 1;
    if let Some(descriptor) = descriptor {
        unsafe {
            let length = libc::CMSG_SPACE(size_of::<RawFd>() as u32) as usize;
            message.msg_control = control.as_mut_ptr().cast();
            message.msg_controllen = length as _;
            let header = libc::CMSG_FIRSTHDR(&message);
            (*header).cmsg_level = libc::SOL_SOCKET;
            (*header).cmsg_type = libc::SCM_RIGHTS;
            (*header).cmsg_len = libc::CMSG_LEN(size_of::<RawFd>() as u32) as _;
            std::ptr::write_unaligned(libc::CMSG_DATA(header).cast::<RawFd>(), descriptor);
        }
    }
    unsafe {
        libc::sendmsg(socket.as_raw_fd(), &message, 0);
    }
}

pub fn receive(socket: &OwnedFd) -> Result<OwnedFd, String> {
    let mut payload = [0u8; 512];
    let mut control = [0u8; SPACE];
    let mut io = libc::iovec {
        iov_base: payload.as_mut_ptr().cast(),
        iov_len: payload.len(),
    };
    let mut message: libc::msghdr = unsafe { std::mem::zeroed() };
    message.msg_iov = &mut io;
    message.msg_iovlen = 1;
    message.msg_control = control.as_mut_ptr().cast();
    message.msg_controllen = control.len() as _;
    let received = unsafe { libc::recvmsg(socket.as_raw_fd(), &mut message, libc::MSG_CMSG_CLOEXEC) };
    if received <= 0 {
        return Err("the recorder's child ended before it could install the filter".to_owned());
    }
    unsafe {
        let header = libc::CMSG_FIRSTHDR(&message);
        if !header.is_null() && (*header).cmsg_level == libc::SOL_SOCKET && (*header).cmsg_type == libc::SCM_RIGHTS {
            let descriptor = std::ptr::read_unaligned(libc::CMSG_DATA(header).cast::<RawFd>());
            return Ok(OwnedFd::from_raw_fd(descriptor));
        }
    }
    Err(String::from_utf8_lossy(&payload[..received as usize]).into_owned())
}
