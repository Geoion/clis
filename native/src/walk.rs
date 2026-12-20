//! Shared repository walk for search and file listing.
//!
//! Hidden paths and gitignore rules are skipped. File patterns accept the
//! same brace and comma forms as the Python tools.

use std::path::{Component, Path, PathBuf};
use std::sync::Mutex;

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

/// Files under ``root`` that survive ignore rules and ``globs``.
///
/// ``recursive`` false keeps only the directory itself, matching a non-recursive list.
pub fn candidate_files(root: &Path, globs: &GlobFilter, recursive: bool) -> Vec<PathBuf> {
    let mut files = Vec::new();
    if root.is_file() {
        if !has_hidden_component(root) && globs.matches(root) {
            files.push(root.to_path_buf());
        }
        return files;
    }
    if !recursive {
        for entry in walker(root, false) {
            let Ok(entry) = entry else {
                continue;
            };
            let is_file = entry
                .file_type()
                .map(|kind| kind.is_file())
                .unwrap_or(false);
            if !is_file {
                continue;
            }
            let path = entry.path();
            if has_hidden_component(path) || !globs.matches(path) {
                continue;
            }
            files.push(path.to_path_buf());
        }
        files.sort();
        return files;
    }

    let collected = Mutex::new(Vec::new());
    let mut builder = WalkBuilder::new(root);
    configure_walk(&mut builder, true);
    builder.threads(
        std::thread::available_parallelism()
            .map(|count| count.get())
            .unwrap_or(1)
            .min(8),
    );
    let mut collector = FileCollector {
        globs,
        collected: &collected,
    };
    builder.build_parallel().visit(&mut collector);
    let mut files = collected.into_inner().expect("walk files");
    files.sort();
    files
}

struct FileCollector<'a> {
    globs: &'a GlobFilter,
    collected: &'a Mutex<Vec<PathBuf>>,
}

struct FileVisitor<'a> {
    globs: &'a GlobFilter,
    collected: &'a Mutex<Vec<PathBuf>>,
    local: Vec<PathBuf>,
}

impl<'s> ParallelVisitorBuilder<'s> for FileCollector<'s> {
    fn build(&mut self) -> Box<dyn ParallelVisitor + 's> {
        Box::new(FileVisitor {
            globs: self.globs,
            collected: self.collected,
            local: Vec::new(),
        })
    }
}

impl ParallelVisitor for FileVisitor<'_> {
    fn visit(&mut self, entry: Result<DirEntry, ignore::Error>) -> WalkState {
        let Ok(entry) = entry else {
            return WalkState::Continue;
        };
        let is_file = entry
            .file_type()
            .map(|kind| kind.is_file())
            .unwrap_or(false);
        if !is_file {
            return WalkState::Continue;
        }
        let path = entry.path();
        if has_hidden_component(path) || !self.globs.matches(path) {
            return WalkState::Continue;
        }
        self.local.push(path.to_path_buf());
        WalkState::Continue
    }
}

impl Drop for FileVisitor<'_> {
    fn drop(&mut self) {
        if self.local.is_empty() {
            return;
        }
        if let Ok(mut collected) = self.collected.lock() {
            collected.append(&mut self.local);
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
