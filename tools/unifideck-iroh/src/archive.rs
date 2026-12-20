//! Deterministic tar.gz save-folder packing and path-traversal-safe unpacking.

use std::fs::{self, File};
use std::io::{self, BufReader, BufWriter, Read, Write};
use std::path::{Component, Path, PathBuf};

use anyhow::{bail, Context, Result};
use flate2::read::GzDecoder;
use flate2::write::GzEncoder;
use flate2::Compression;
use globset::{Glob, GlobSet, GlobSetBuilder};
use sha2::{Digest, Sha256};

const EXCLUDED_NAMES: &[&str] = &[".unifideck_sync.json", ".DS_Store", "desktop.ini"];

#[derive(Debug, Clone)]
pub struct PackedArchive {
    pub bytes: Vec<u8>,
    pub file_count: usize,
    pub total_bytes: u64,
    pub content_sha256: String,
}

fn build_globset(globs: &[String]) -> Result<Option<GlobSet>> {
    if globs.is_empty() {
        return Ok(None);
    }
    let mut builder = GlobSetBuilder::new();
    for pattern in globs {
        let trimmed = pattern.trim();
        if !trimmed.is_empty() {
            builder.add(Glob::new(trimmed).with_context(|| format!("invalid glob: {trimmed}"))?);
        }
    }
    Ok(Some(builder.build()?))
}

fn collect_files(
    root: &Path,
    dir: &Path,
    globs: Option<&GlobSet>,
    out: &mut Vec<PathBuf>,
) -> Result<()> {
    let mut entries: Vec<PathBuf> = fs::read_dir(dir)
        .with_context(|| format!("read_dir {}", dir.display()))?
        .filter_map(|e| e.ok().map(|entry| entry.path()))
        .collect();
    entries.sort();

    for path in entries {
        let meta = match fs::symlink_metadata(&path) {
            Ok(m) => m,
            Err(_) => continue,
        };
        if meta.file_type().is_symlink() {
            continue;
        }
        let name = path.file_name().and_then(|n| n.to_str()).unwrap_or("");
        if EXCLUDED_NAMES.contains(&name) || name.ends_with(".tmp") {
            continue;
        }
        if meta.is_dir() {
            // When include_globs is set for root-save engines (e.g. RGSS Save*.rvdata2),
            // stay shallow unless a glob explicitly matches a path containing '/'.
            if globs.is_none() {
                collect_files(root, &path, globs, out)?;
            }
            continue;
        }
        if !meta.is_file() {
            continue;
        }
        let rel = path.strip_prefix(root).context("strip_prefix")?;
        if let Some(gs) = globs {
            let rel_str = rel.to_string_lossy();
            if !gs.is_match(rel_str.as_ref()) && !gs.is_match(name) {
                continue;
            }
        }
        out.push(rel.to_path_buf());
    }
    Ok(())
}

/// Pack files under `local_dir` into a deterministic gzip-compressed tarball.
pub fn pack_save_dir(local_dir: &Path, include_globs: &[String]) -> Result<PackedArchive> {
    if !local_dir.is_dir() {
        bail!("save directory does not exist: {}", local_dir.display());
    }
    let globset = build_globset(include_globs)?;
    let mut rel_files = Vec::new();
    collect_files(local_dir, local_dir, globset.as_ref(), &mut rel_files)?;
    rel_files.sort();

    if rel_files.is_empty() {
        bail!("no save files found in {}", local_dir.display());
    }

    let mut hasher = Sha256::new();
    let mut total_bytes: u64 = 0;
    let mut gz_buf = Vec::new();
    {
        let encoder = GzEncoder::new(&mut gz_buf, Compression::fast());
        let mut tar_builder = tar::Builder::new(encoder);

        for rel in &rel_files {
            let abs = local_dir.join(rel);
            let meta = fs::metadata(&abs).with_context(|| format!("stat {}", abs.display()))?;
            let size = meta.len();
            let rel_unix = rel.to_string_lossy().replace('\\', "/");

            hasher.update(rel_unix.as_bytes());
            hasher.update(b"\0");
            hasher.update(&size.to_le_bytes());
            total_bytes += size;

            // Stream through a 64 KiB buffer for hashing without double-statting.
            struct HashingReader<'a, R> {
                inner: R,
                hasher: &'a mut Sha256,
            }
            impl<R: Read> Read for HashingReader<'_, R> {
                fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
                    let n = self.inner.read(buf)?;
                    if n > 0 {
                        self.hasher.update(&buf[..n]);
                    }
                    Ok(n)
                }
            }

            let file = File::open(&abs).with_context(|| format!("open {}", abs.display()))?;
            let mut reader = HashingReader {
                inner: BufReader::with_capacity(64 * 1024, file),
                hasher: &mut hasher,
            };

            let mut header = tar::Header::new_gnu();
            header.set_size(size);
            header.set_mode(0o644);
            header.set_mtime(
                meta.modified()
                    .ok()
                    .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
                    .map(|d| d.as_secs())
                    .unwrap_or(0),
            );
            header.set_cksum();
            tar_builder
                .append_data(&mut header, &rel_unix, &mut reader)
                .with_context(|| format!("append tar entry {rel_unix}"))?;
        }
        let encoder = tar_builder.into_inner().context("finish tar")?;
        encoder.finish().context("finish gzip")?;
    }

    Ok(PackedArchive {
        bytes: gz_buf,
        file_count: rel_files.len(),
        total_bytes,
        content_sha256: hex::encode(hasher.finalize()),
    })
}

fn safe_relative_path(entry_path: &Path) -> Result<PathBuf> {
    let mut clean = PathBuf::new();
    for comp in entry_path.components() {
        match comp {
            Component::Normal(part) => clean.push(part),
            Component::CurDir => {}
            Component::ParentDir | Component::RootDir | Component::Prefix(_) => {
                bail!("unsafe tar entry path: {}", entry_path.display());
            }
        }
    }
    if clean.as_os_str().is_empty() {
        bail!("empty tar entry path");
    }
    Ok(clean)
}

/// Safely unpack a tar.gz save bundle into `dest_dir`, rejecting traversal entries.
pub fn unpack_save_archive(archive_bytes: &[u8], dest_dir: &Path) -> Result<usize> {
    fs::create_dir_all(dest_dir)
        .with_context(|| format!("create_dir_all {}", dest_dir.display()))?;
    let canonical_root = dest_dir
        .canonicalize()
        .with_context(|| format!("canonicalize {}", dest_dir.display()))?;

    let decoder = GzDecoder::new(archive_bytes);
    let mut archive = tar::Archive::new(decoder);
    let mut extracted = 0usize;

    for entry_res in archive.entries().context("read tar entries")? {
        let mut entry = entry_res.context("tar entry")?;
        let entry_type = entry.header().entry_type();
        if !entry_type.is_file() && !entry_type.is_dir() {
            continue;
        }
        let raw_path = entry.path().context("entry path")?.into_owned();
        let rel = safe_relative_path(&raw_path)?;
        let target = canonical_root.join(&rel);
        if !target.starts_with(&canonical_root) {
            bail!("tar entry escapes destination: {}", raw_path.display());
        }
        if entry_type.is_dir() {
            fs::create_dir_all(&target)?;
            continue;
        }
        if let Some(parent) = target.parent() {
            fs::create_dir_all(parent)?;
        }
        let tmp = target.with_extension("iroh.tmp");
        {
            let f = File::create(&tmp)?;
            let mut writer = BufWriter::with_capacity(64 * 1024, f);
            io::copy(&mut entry, &mut writer)?;
            writer.flush()?;
        }
        fs::rename(&tmp, &target)?;
        extracted += 1;
    }
    Ok(extracted)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pack_and_unpack_roundtrip_and_glob_filter() {
        let src = tempfile::tempdir().unwrap();
        fs::write(src.path().join("Save01.rvdata2"), b"save-data-1").unwrap();
        fs::write(src.path().join("Game.rgss3a"), b"huge-asset-blob").unwrap();
        fs::write(src.path().join(".unifideck_sync.json"), b"{}").unwrap();

        let packed = pack_save_dir(src.path(), &["Save*.rvdata2".to_string()]).unwrap();
        assert_eq!(packed.file_count, 1);
        assert_eq!(packed.total_bytes, 11);

        let dst = tempfile::tempdir().unwrap();
        let count = unpack_save_archive(&packed.bytes, dst.path()).unwrap();
        assert_eq!(count, 1);
        assert_eq!(fs::read(dst.path().join("Save01.rvdata2")).unwrap(), b"save-data-1");
        assert!(!dst.path().join("Game.rgss3a").exists());
    }

    #[test]
    fn safe_relative_path_rejects_traversal() {
        assert!(safe_relative_path(Path::new("../evil.sav")).is_err());
        assert!(safe_relative_path(Path::new("/etc/passwd")).is_err());
        assert!(safe_relative_path(Path::new("sub/save.dat")).is_ok());
    }
}
