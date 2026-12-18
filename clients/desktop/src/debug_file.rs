//! Private, bounded JSONL storage for Linux desktop diagnostics.
use rustix::fs::{self, AtFlags, FileType, FlockOperation, Mode, OFlags, Stat};
use rustix::process::getuid;
use serde_json::Value;
use std::env;
use std::fs::{DirBuilder, File};
use std::io::{self, Write};
use std::os::unix::fs::DirBuilderExt;
use std::path::{Path, PathBuf};

const LOG: &str = "debug.jsonl";
const BACKUP: &str = "debug.jsonl.1";
const MAX_BYTES: usize = 2 * 1024 * 1024;

pub fn describe(error: &io::Error) -> String {
    // Surface the OS code without passing through arbitrary paths or event data.
    let message = match error.kind() {
        io::ErrorKind::WouldBlock => "jurnal ocupat",
        io::ErrorKind::PermissionDenied => "acces refuzat",
        io::ErrorKind::StorageFull => "spațiu insuficient",
        io::ErrorKind::ReadOnlyFilesystem => "sistem de fișiere doar pentru citire",
        io::ErrorKind::NotFound => "director indisponibil",
        io::ErrorKind::Interrupted => "operație întreruptă",
        _ => match error.to_string().as_str() {
            "unsafe state directory" => "permisiuni nesigure pe director",
            "unsafe debug log" => "fișier nesigur sau proprietar diferit",
            "missing state directory" => "director de stare lipsă",
            "oversized debug record" => "înregistrare prea mare",
            _ => "eroare de sistem",
        },
    };
    match error.raw_os_error() {
        Some(code) => format!("{message} (errno {code})"),
        None => message.to_string(),
    }
}

pub fn append(record: &Value) -> io::Result<()> {
    let root = env::var_os("XDG_STATE_HOME")
        .map(PathBuf::from)
        .filter(|p| p.is_absolute())
        .or_else(|| {
            env::var_os("HOME")
                .map(PathBuf::from)
                .filter(|p| p.is_absolute())
                .map(|p| p.join(".local/state"))
        })
        .ok_or_else(|| io::Error::other("missing state directory"))?;
    append_in(&root.join("freefall"), record)
}

fn append_in(path: &Path, record: &Value) -> io::Result<()> {
    let mut line = serde_json::to_vec(record)?;
    line.push(b'\n');
    if line.len() > MAX_BYTES {
        return Err(io::Error::other("oversized debug record"));
    }

    DirBuilder::new().recursive(true).mode(0o700).create(path)?;
    let dir = fs::open(
        path,
        OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::empty(),
    )?;
    let info = fs::fstat(&dir)?;
    if info.st_uid != getuid().as_raw() || info.st_mode & 0o022 != 0 {
        return Err(io::Error::other("unsafe state directory"));
    }
    // Serialize the size check and rotation across desktop instances.
    // Retry only before any writes. A stuck peer must not hold up the writer indefinitely.
    let mut retries = [1, 2, 4, 8].into_iter();
    loop {
        match fs::flock(&dir, FlockOperation::NonBlockingLockExclusive) {
            Ok(()) => break,
            Err(err @ (rustix::io::Errno::AGAIN | rustix::io::Errno::INTR)) => {
                let delay = retries.next().ok_or(err)?;
                std::thread::sleep(std::time::Duration::from_millis(delay));
            }
            Err(err) => return Err(err.into()),
        }
    }
    if info.st_mode & 0o7777 != 0o700 {
        fs::fchmod(&dir, Mode::RWXU)?;
    }

    let mut file = open_log(&dir)?;
    if file.metadata()?.len() > (MAX_BYTES - line.len()) as u64 {
        check_entry(&dir, BACKUP)?;
        fs::renameat(&dir, LOG, &dir, BACKUP)?;
        file = open_log(&dir)?;
    }
    file.write_all(&line)
}

fn check_file(info: &Stat) -> io::Result<()> {
    if FileType::from_raw_mode(info.st_mode) != FileType::RegularFile
        || info.st_nlink != 1
        || info.st_uid != getuid().as_raw()
    {
        return Err(io::Error::other("unsafe debug log"));
    }
    Ok(())
}

fn check_entry(dir: &std::os::fd::OwnedFd, name: &str) -> io::Result<()> {
    match fs::statat(dir, name, AtFlags::SYMLINK_NOFOLLOW) {
        Ok(info) => check_file(&info),
        Err(rustix::io::Errno::NOENT) => Ok(()),
        Err(err) => Err(err.into()),
    }
}

fn open_log(dir: &std::os::fd::OwnedFd) -> io::Result<File> {
    // Avoid opening devices and revalidate the actual descriptor before chmod or write.
    check_entry(dir, LOG)?;
    let mode = Mode::RUSR | Mode::WUSR;
    let fd = fs::openat(
        dir,
        LOG,
        OFlags::WRONLY
            | OFlags::APPEND
            | OFlags::CREATE
            | OFlags::NOFOLLOW
            | OFlags::NONBLOCK
            | OFlags::CLOEXEC
            | OFlags::NOCTTY,
        mode,
    )?;
    let info = fs::fstat(&fd)?;
    check_file(&info)?;
    if info.st_mode & 0o7777 != 0o600 {
        fs::fchmod(&fd, mode)?;
    }
    Ok(fd.into())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use std::fs::{self, Permissions};
    use std::os::unix::fs::{PermissionsExt, symlink};

    fn with_dir(test: impl FnOnce(&Path)) {
        let root = env::temp_dir().join(format!(
            "freefall-debug-{}-{:?}",
            std::process::id(),
            std::thread::current().id()
        ));
        DirBuilder::new().mode(0o700).create(&root).unwrap();
        test(&root.join("freefall"));
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn appends_private_compact_lines_and_rotates_once() {
        with_dir(|dir| {
            let log = dir.join(LOG);
            let backup = dir.join(BACKUP);
            let record = json!({"msg":"one\ntwo"});
            append_in(dir, &record).unwrap();
            fs::set_permissions(&log, Permissions::from_mode(0o644)).unwrap();
            append_in(dir, &record).unwrap();
            assert_eq!(fs::read_to_string(&log).unwrap(), "{\"msg\":\"one\\ntwo\"}\n".repeat(2));
            assert_eq!(dir.metadata().unwrap().permissions().mode() & 0o777, 0o700);
            assert_eq!(log.metadata().unwrap().permissions().mode() & 0o777, 0o600);
            File::options()
                .write(true)
                .open(&log)
                .unwrap()
                .set_len(MAX_BYTES as u64 - 2)
                .unwrap();
            append_in(dir, &json!(1)).unwrap();
            assert!(!backup.exists());
            append_in(dir, &json!(2)).unwrap();
            assert_eq!(backup.metadata().unwrap().len(), MAX_BYTES as u64);
            assert_eq!(fs::read(&log).unwrap(), b"2\n");
            let full = Value::String("x".repeat(MAX_BYTES - 3));
            append_in(dir, &full).unwrap();
            assert_eq!(fs::read(&backup).unwrap(), b"2\n");
            assert!(append_in(dir, &Value::String("x".repeat(MAX_BYTES))).is_err());
            assert_eq!(fs::read(&backup).unwrap(), b"2\n");
        });
    }

    #[test]
    fn a_busy_directory_never_allows_an_unlocked_write() {
        with_dir(|dir| {
            DirBuilder::new().mode(0o700).create(dir).unwrap();
            let peer = File::open(dir).unwrap();
            rustix::fs::flock(&peer, FlockOperation::NonBlockingLockExclusive).unwrap();
            assert_eq!(append_in(dir, &json!(1)).unwrap_err().kind(), io::ErrorKind::WouldBlock);
            assert!(!dir.join(LOG).exists());
            drop(peer);
            append_in(dir, &json!(2)).unwrap();
            assert_eq!(fs::read(dir.join(LOG)).unwrap(), b"2\n");
        });
    }

    #[test]
    fn refuses_unsafe_directory_and_entries_even_at_rotation() {
        with_dir(|dir| {
            let root = dir.parent().unwrap();
            symlink(root, dir).unwrap();
            assert!(append_in(dir, &Value::Null).is_err());
            fs::remove_file(dir).unwrap();
            fs::create_dir(dir).unwrap();
            fs::set_permissions(dir, Permissions::from_mode(0o777)).unwrap();
            assert!(append_in(dir, &Value::Null).is_err());
            fs::set_permissions(dir, Permissions::from_mode(0o700)).unwrap();
            let target = root.join("target");
            fs::write(&target, b"untouched").unwrap();
            for name in [LOG, BACKUP] {
                let path = dir.join(name);
                symlink(&target, &path).unwrap();
                assert!(append_in(dir, &Value::Null).is_err());
                fs::remove_file(&path).unwrap();
                fs::hard_link(&target, &path).unwrap();
                assert!(append_in(dir, &Value::Null).is_err());
                fs::remove_file(&path).unwrap();
                rustix::fs::mkfifoat(rustix::fs::CWD, &path, Mode::RUSR).unwrap();
                assert!(append_in(dir, &Value::Null).is_err());
                fs::remove_file(&path).unwrap();
                assert_eq!(fs::read(&target).unwrap(), b"untouched");
                if name == LOG {
                    File::create(dir.join(LOG)).unwrap().set_len(MAX_BYTES as u64).unwrap();
                }
            }
        });
    }
}
