use std::collections::HashMap;
use std::io::{self, Write};

#[derive(PartialEq, Eq, Hash)]
struct Key {
    call: &'static str,
    path: Vec<u8>,
    to: Option<Vec<u8>>,
    flags: Option<u64>,
    found: Option<bool>,
}

pub struct Record<W: Write> {
    out: W,
    seen: HashMap<Key, usize>,
    repeats: Vec<u64>,
    pending: bool,
    failure: Option<io::Error>,
}

impl<W: Write> Record<W> {
    pub fn new(out: W) -> Self {
        Record {
            out,
            seen: HashMap::new(),
            repeats: Vec::new(),
            pending: false,
            failure: None,
        }
    }

    pub fn access(
        &mut self,
        call: &'static str,
        path: &[u8],
        to: Option<&[u8]>,
        flags: Option<u64>,
        found: Option<bool>,
    ) {
        assert!(!path.is_empty(), "a recorded access names a path");
        assert!(to.is_none_or(|to| !to.is_empty()), "a rename names where to");
        assert!(
            found.is_none() || flags.is_some(),
            "only an open is checked for what it found"
        );
        let key = Key {
            call,
            path: path.to_vec(),
            to: to.map(<[u8]>::to_vec),
            flags,
            found,
        };
        if let Some(line) = self.seen.get(&key) {
            assert!(*line < self.repeats.len(), "a seen access has its counter");
            self.repeats[*line] += 1;
            return;
        }
        let mut line = Vec::with_capacity(64 + path.len());
        line.extend_from_slice(b"{\"event\":\"access\",\"call\":\"");
        line.extend_from_slice(call.as_bytes());
        line.extend_from_slice(b"\",\"path\":");
        json_string(&mut line, path);
        if let Some(to) = to {
            line.extend_from_slice(b",\"to\":");
            json_string(&mut line, to);
        }
        if let Some(flags) = flags {
            line.extend_from_slice(format!(",\"flags\":{flags}").as_bytes());
        }
        if let Some(found) = found {
            line.extend_from_slice(format!(",\"found\":{found}").as_bytes());
        }
        line.extend_from_slice(b"}\n");
        self.write(&line);
        self.seen.insert(key, self.repeats.len());
        self.repeats.push(0);
        assert_eq!(
            self.seen.len(),
            self.repeats.len(),
            "every distinct access has one counter"
        );
    }

    pub fn unrecorded(&mut self, detail: &str) {
        let mut line = b"{\"event\":\"unrecorded\",\"detail\":".to_vec();
        json_string(&mut line, detail.as_bytes());
        line.extend_from_slice(b"}\n");
        self.write(&line);
    }

    pub fn pending(&self) -> bool {
        self.pending
    }

    pub fn flush(&mut self) {
        if let Err(error) = self.out.flush() {
            self.failure.get_or_insert(error);
        }
        self.pending = false;
    }

    pub fn finish(mut self) -> Result<W, io::Error> {
        let repeats = std::mem::take(&mut self.repeats);
        for (line, times) in repeats.iter().enumerate().filter(|(_, times)| **times > 0) {
            self.write(format!("{{\"event\":\"repeated\",\"line\":{line},\"times\":{times}}}\n").as_bytes());
        }
        self.flush();
        match self.failure {
            Some(error) => Err(error),
            None => Ok(self.out),
        }
    }

    fn write(&mut self, line: &[u8]) {
        if self.failure.is_some() {
            return;
        }
        if let Err(error) = self.out.write_all(line) {
            self.failure = Some(error);
        }
        self.pending = true;
    }
}

fn json_string(out: &mut Vec<u8>, bytes: &[u8]) {
    let start = out.len();
    out.push(b'"');
    for chunk in bytes.utf8_chunks() {
        for character in chunk.valid().chars() {
            match character {
                '"' => out.extend_from_slice(b"\\\""),
                '\\' => out.extend_from_slice(b"\\\\"),
                '\n' => out.extend_from_slice(b"\\n"),
                '\t' => out.extend_from_slice(b"\\t"),
                '\r' => out.extend_from_slice(b"\\r"),
                control if (control as u32) < 0x20 || control == '\u{7f}' => {
                    out.extend_from_slice(format!("\\u{:04x}", control as u32).as_bytes());
                }
                other => {
                    let mut encoded = [0u8; 4];
                    out.extend_from_slice(other.encode_utf8(&mut encoded).as_bytes());
                }
            }
        }
        for byte in chunk.invalid() {
            out.extend_from_slice(format!("\\udc{byte:02x}").as_bytes());
        }
    }
    out.push(b'"');
    assert!(
        std::str::from_utf8(&out[start..]).is_ok() && out[start + 1..out.len() - 1].iter().all(|byte| *byte >= 0x20),
        "a JSON string is UTF-8 with every control character escaped"
    );
}

#[cfg(test)]
mod tests {
    use super::*;

    fn written(build: impl FnOnce(&mut Record<Vec<u8>>)) -> String {
        let mut record = Record::new(Vec::new());
        build(&mut record);
        String::from_utf8(record.finish().expect("written")).expect("utf-8")
    }

    #[test]
    fn an_access_seen_again_is_counted_not_written_again() {
        let text = written(|record| {
            record.access("openat", b"/etc/hostname", None, Some(0), None);
            record.access("openat", b"data.csv", None, Some(0), None);
            record.access("openat", b"/etc/hostname", None, Some(0), None);
            record.access("openat", b"/etc/hostname", None, Some(0), None);
            record.access("openat", b"/etc/hostname", None, Some(1), None);
            record.access("renameat2", b"a", Some(b"b"), None, None);
        });
        assert_eq!(
            text,
            concat!(
                "{\"event\":\"access\",\"call\":\"openat\",\"path\":\"/etc/hostname\",\"flags\":0}\n",
                "{\"event\":\"access\",\"call\":\"openat\",\"path\":\"data.csv\",\"flags\":0}\n",
                "{\"event\":\"access\",\"call\":\"openat\",\"path\":\"/etc/hostname\",\"flags\":1}\n",
                "{\"event\":\"access\",\"call\":\"renameat2\",\"path\":\"a\",\"to\":\"b\"}\n",
                "{\"event\":\"repeated\",\"line\":0,\"times\":2}\n",
            )
        );
    }

    #[test]
    fn paths_are_written_as_python_reads_them_with_fsdecode() {
        let mut out = Vec::new();
        json_string(&mut out, b"caf\xc3\xa9 \"q\"\\\n\x01\xff.txt");
        assert_eq!(
            String::from_utf8(out).expect("ascii"),
            "\"café \\\"q\\\"\\\\\\n\\u0001\\udcff.txt\""
        );
    }

    #[test]
    #[should_panic(expected = "a recorded access names a path")]
    fn an_access_naming_no_path_breaks_a_contract() {
        Record::new(Vec::new()).access("openat", b"", None, Some(0), None);
    }

    #[test]
    #[should_panic(expected = "only an open is checked for what it found")]
    fn a_found_mark_without_open_flags_breaks_a_contract() {
        Record::new(Vec::new()).access("unlinkat", b"x", None, None, Some(true));
    }

    #[test]
    fn a_failure_to_write_is_kept_and_returned() {
        struct Full;
        impl Write for Full {
            fn write(&mut self, _: &[u8]) -> io::Result<usize> {
                Err(io::Error::from(io::ErrorKind::StorageFull))
            }
            fn flush(&mut self) -> io::Result<()> {
                Ok(())
            }
        }
        let mut record = Record::new(Full);
        record.access("openat", b"x", None, None, None);
        assert!(record.finish().is_err());
    }
}
