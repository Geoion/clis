//! Shared repository walk for search and file listing.
//!
//! Hidden paths and gitignore rules are skipped. File patterns accept the
//! same brace and comma forms as the Python tools.

use std::fs;
use std::path::{Component, Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Mutex;
use std::time::SystemTime;

use globset::GlobBuilder;
use ignore::{DirEntry, ParallelVisitor, ParallelVisitorBuilder, WalkBuilder, WalkState};

pub struct GlobFilter {
    matchers: Vec<(bool, globset::GlobMatcher)>,
}

impl GlobFilter {
    pub fn from_pattern(pattern: &str) -> Result<Self, String> {
        let patterns = expand_file_pattern(pattern);
        if patterns.is_empty() {
            return Ok(Self {
                matchers: Vec::new(),
            });
        }
        let mut matchers = Vec::new();
        for pattern in patterns {
            if pattern == "*" {
                return Ok(Self {
                    matchers: Vec::new(),
                });
            }
            let has_slash = pattern.contains('/');
            let expression = if has_slash {
                format!("**/{pattern}")
            } else {
                pattern
            };
            let glob = GlobBuilder::new(&expression)
                .literal_separator(true)
                .build()
                .map_err(|err| err.to_string())?;
            matchers.push((has_slash, glob.compile_matcher()));
        }
        Ok(Self { matchers })
    }

    pub fn matches(&self, path: &Path) -> bool {
        if self.matchers.is_empty() {
            return true;
        }
        let name = path.file_name().unwrap_or_default();
        self.matchers.iter().any(|(has_slash, matcher)| {
            if *has_slash {
                matcher.is_match(path)
            } else {
                matcher.is_match(name)
            }
        })
    }
}

pub fn expand_file_pattern(pattern: &str) -> Vec<String> {
    let pattern = pattern.trim();
    if pattern.is_empty() || pattern == "*" {
        return Vec::new();
    }
    if let Some(expanded) = expand_braces(pattern) {
        return expanded;
    }
    if pattern.contains(',') {
        return pattern
            .split(',')
            .map(str::trim)
            .filter(|part| !part.is_empty())
            .map(str::to_string)
            .collect();
    }
    vec![pattern.to_string()]
}

/// One ``*.{py,js}`` group, matching the Python ``re.match`` used by GrepTool.
fn expand_braces(pattern: &str) -> Option<Vec<String>> {
    let expression = regex::Regex::new(r"^(.*)\{([^}]+)\}(.*)$").ok()?;
    let captures = expression.captures(pattern)?;
    let prefix = captures.get(1)?.as_str();
    let body = captures.get(2)?.as_str();
    let suffix = captures.get(3)?.as_str();
    if body.is_empty() {
        return None;
    }
    Some(
        body.split(',')
            .map(|part| format!("{prefix}{part}{suffix}"))
            .collect(),
    )
}

pub fn has_hidden_component(path: &Path) -> bool {
    path.components().any(|component| match component {
        Component::Normal(name) => name.as_encoded_bytes().first() == Some(&b'.'),
        _ => false,
    })
}

pub fn display_path_from(cwd: Option<&Path>, path: &Path) -> String {
    match cwd {
        Some(cwd) => path
            .strip_prefix(cwd)
            .unwrap_or(path)
            .display()
            .to_string(),
        None => path.display().to_string(),
    }
}

fn relative_posix(root: &Path, file: &Path) -> String {
    let relative = file.strip_prefix(root).unwrap_or(file);
    let mut out = String::new();
    for component in relative.components() {
        if let Component::Normal(name) = component {
            if !out.is_empty() {
                out.push('/');
            }
            out.push_str(&name.to_string_lossy());
        }
    }
    if out.is_empty() {
        relative.display().to_string()
    } else {
        out
    }
}

fn skip_dir_name(name: &std::ffi::OsStr) -> bool {
    matches!(
        name.to_str(),
        Some(
            ".git"
                | ".hg"
                | ".svn"
                | ".venv"
                | "venv"
                | "node_modules"
                | "__pycache__"
                | ".mypy_cache"
                | ".pytest_cache"
                | ".ruff_cache"
                | ".tox"
                | "target"
                | "dist"
        )
    )
}

fn configure_walk(builder: &mut WalkBuilder, recursive: bool) {
    builder
        .hidden(true)
        .git_ignore(true)
        .git_global(true)
        .git_exclude(true)
        .ignore(true)
        .parents(true)
        .filter_entry(|entry| {
            if entry.depth() == 0 {
                return true;
            }
            let is_dir = entry
                .file_type()
                .map(|kind| kind.is_dir())
                .unwrap_or(false);
            !(is_dir && skip_dir_name(entry.file_name()))
        });
    if !recursive {
        builder.max_depth(Some(1));
    }
}

fn walker(root: &Path, recursive: bool) -> ignore::Walk {
    let mut builder = WalkBuilder::new(root);
    configure_walk(&mut builder, recursive);
    builder.build()
}

const INDEX_CAP: usize = 8;

#[derive(Clone)]
struct DirStamp {
    path: PathBuf,
    mtime: SystemTime,
    names: Vec<String>,
}

struct WalkIndex {
    root: PathBuf,
    recursive: bool,
    dirs: Vec<DirStamp>,
    files: Vec<PathBuf>,
}

struct WalkSnapshot {
    files: Vec<PathBuf>,
    dirs: Vec<DirStamp>,
}

static INDEX: Mutex<Vec<WalkIndex>> = Mutex::new(Vec::new());
static CACHE_HITS: AtomicU64 = AtomicU64::new(0);

fn canonical_root(root: &Path) -> PathBuf {
    root.canonicalize().unwrap_or_else(|_| root.to_path_buf())
}

fn dir_mtime(path: &Path) -> Option<SystemTime> {
    fs::metadata(path).ok()?.modified().ok()
}

fn dir_names(path: &Path) -> Option<Vec<String>> {
    let mut names = Vec::new();
    for entry in fs::read_dir(path).ok()? {
        let entry = entry.ok()?;
        names.push(entry.file_name().to_string_lossy().into_owned());
    }
    names.sort();
    Some(names)
}

fn dir_stamp(path: &Path) -> Option<DirStamp> {
    Some(DirStamp {
        path: path.to_path_buf(),
        mtime: dir_mtime(path)?,
        names: dir_names(path)?,
    })
}

fn stamp_fresh(dirs: &[DirStamp]) -> bool {
    dirs.iter().all(|stamp| {
        dir_mtime(&stamp.path).as_ref() == Some(&stamp.mtime)
            && dir_names(&stamp.path).as_ref() == Some(&stamp.names)
    })
}

fn cached_snapshot(root: &Path, recursive: bool) -> Option<Vec<PathBuf>> {
    let key = canonical_root(root);
    let (dirs, files) = {
        let guard = INDEX.lock().ok()?;
        let found = guard
            .iter()
            .find(|entry| entry.root == key && entry.recursive == recursive)?;
        (found.dirs.clone(), found.files.clone())
    };
    if !stamp_fresh(&dirs) {
        return None;
    }
    CACHE_HITS.fetch_add(1, Ordering::Relaxed);
    Some(files)
}

fn store_snapshot(root: &Path, recursive: bool, snapshot: &WalkSnapshot) {
    let key = canonical_root(root);
    let Ok(mut guard) = INDEX.lock() else {
        return;
    };
    guard.retain(|entry| !(entry.root == key && entry.recursive == recursive));
    if guard.len() >= INDEX_CAP {
        guard.remove(0);
    }
    guard.push(WalkIndex {
        root: key,
        recursive,
        dirs: snapshot.dirs.clone(),
        files: snapshot.files.clone(),
    });
}

/// Drop the process walk index. Tests use this between temporary trees.
pub fn clear_walk_cache() {
    if let Ok(mut guard) = INDEX.lock() {
        guard.clear();
    }
    CACHE_HITS.store(0, Ordering::Relaxed);
}

pub fn walk_cache_hits() -> u64 {
    CACHE_HITS.load(Ordering::Relaxed)
}

fn indexed_files(root: &Path, recursive: bool) -> Vec<PathBuf> {
    if let Some(files) = cached_snapshot(root, recursive) {
        return files;
    }
    let snapshot = if recursive {
        walk_recursive(root)
    } else {
        walk_shallow(root)
    };
    store_snapshot(root, recursive, &snapshot);
    snapshot.files
}

fn walk_shallow(root: &Path) -> WalkSnapshot {
    let mut files = Vec::new();
    let mut dirs = Vec::new();
    for entry in walker(root, false) {
        let Ok(entry) = entry else {
            continue;
        };
        let path = entry.path();
        let is_dir = entry
            .file_type()
            .map(|kind| kind.is_dir())
            .unwrap_or(false);
        if is_dir {
            if let Some(stamp) = dir_stamp(path) {
                dirs.push(stamp);
            }
            continue;
        }
        let is_file = entry
            .file_type()
            .map(|kind| kind.is_file())
            .unwrap_or(false);
        if !is_file || has_hidden_component(path) {
            continue;
        }
        files.push(path.to_path_buf());
    }
    files.sort();
    WalkSnapshot { files, dirs }
}

fn walk_recursive(root: &Path) -> WalkSnapshot {
    let collected_files = Mutex::new(Vec::new());
    let collected_dirs = Mutex::new(Vec::new());
    let mut builder = WalkBuilder::new(root);
    configure_walk(&mut builder, true);
    builder.threads(
        std::thread::available_parallelism()
            .map(|count| count.get())
            .unwrap_or(1)
            .min(8),
    );
    let mut collector = FileCollector {
        files: &collected_files,
        dirs: &collected_dirs,
    };
    builder.build_parallel().visit(&mut collector);
    let mut files = collected_files.into_inner().expect("walk files");
    let dirs = collected_dirs.into_inner().expect("walk dirs");
    files.sort();
    WalkSnapshot { files, dirs }
}

/// Files under ``root`` that survive ignore rules and ``globs``.
///
/// ``recursive`` false keeps only the directory itself, matching a non-recursive list.
/// Repeated calls reuse one walk until a cached directory mtime changes.
pub fn candidate_files(root: &Path, globs: &GlobFilter, recursive: bool) -> Vec<PathBuf> {
    if root.is_file() {
        if !has_hidden_component(root) && globs.matches(root) {
            return vec![root.to_path_buf()];
        }
        return Vec::new();
    }
    indexed_files(root, recursive)
        .into_iter()
        .filter(|path| globs.matches(path))
        .collect()
}

struct FileCollector<'a> {
    files: &'a Mutex<Vec<PathBuf>>,
    dirs: &'a Mutex<Vec<DirStamp>>,
}

struct FileVisitor<'a> {
    files: &'a Mutex<Vec<PathBuf>>,
    dirs: &'a Mutex<Vec<DirStamp>>,
    local_files: Vec<PathBuf>,
    local_dirs: Vec<DirStamp>,
}

impl<'s> ParallelVisitorBuilder<'s> for FileCollector<'s> {
    fn build(&mut self) -> Box<dyn ParallelVisitor + 's> {
        Box::new(FileVisitor {
            files: self.files,
            dirs: self.dirs,
            local_files: Vec::new(),
            local_dirs: Vec::new(),
        })
    }
}

impl ParallelVisitor for FileVisitor<'_> {
    fn visit(&mut self, entry: Result<DirEntry, ignore::Error>) -> WalkState {
        let Ok(entry) = entry else {
            return WalkState::Continue;
        };
        let path = entry.path();
        let is_dir = entry
            .file_type()
            .map(|kind| kind.is_dir())
            .unwrap_or(false);
        if is_dir {
            if let Some(stamp) = dir_stamp(path) {
                self.local_dirs.push(stamp);
            }
            return WalkState::Continue;
        }
        let is_file = entry
            .file_type()
            .map(|kind| kind.is_file())
            .unwrap_or(false);
        if !is_file || has_hidden_component(path) {
            return WalkState::Continue;
        }
        self.local_files.push(path.to_path_buf());
        WalkState::Continue
    }
}

impl Drop for FileVisitor<'_> {
    fn drop(&mut self) {
        if !self.local_files.is_empty() {
            if let Ok(mut collected) = self.files.lock() {
                collected.append(&mut self.local_files);
            }
        }
        if !self.local_dirs.is_empty() {
            if let Ok(mut collected) = self.dirs.lock() {
                collected.append(&mut self.local_dirs);
            }
        }
    }
}

pub struct ListOutput {
    pub error: Option<String>,
    pub files: Vec<String>,
    pub total: usize,
    pub truncated: bool,
}

/// List ignore-aware files. ``max_files`` caps the returned paths; ``total`` is the full count.
pub fn list_files(path: &str, pattern: &str, recursive: bool, max_files: usize) -> ListOutput {
    let root = PathBuf::from(path);
    if !root.exists() {
        return ListOutput {
            error: Some(format!("Path does not exist: {path}")),
            files: Vec::new(),
            total: 0,
            truncated: false,
        };
    }
    if !root.is_dir() {
        return ListOutput {
            error: Some(format!("Path is not a directory: {path}")),
            files: Vec::new(),
            total: 0,
            truncated: false,
        };
    }
    let globs = match GlobFilter::from_pattern(pattern) {
        Ok(globs) => globs,
        Err(err) => {
            return ListOutput {
                error: Some(err),
                files: Vec::new(),
                total: 0,
                truncated: false,
            };
        }
    };
    let found = candidate_files(&root, &globs, recursive);
    let total = found.len();
    let truncated = max_files > 0 && total > max_files;
    let kept = if truncated { max_files } else { total };
    let files = found
        .into_iter()
        .take(kept)
        .map(|file| relative_posix(&root, &file))
        .collect();
    ListOutput {
        error: None,
        files,
        total,
        truncated,
    }
}
