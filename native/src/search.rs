//! Repository search using the same crates as ripgrep.
//!
//! Hidden paths and gitignore rules are skipped. Patterns the Rust regex
//! engine cannot compile are reported so Python can scan them instead.

use std::fs;
use std::path::{Component, Path, PathBuf};

use globset::GlobBuilder;
use grep_regex::RegexMatcherBuilder;
use grep_searcher::sinks::UTF8;
use grep_searcher::SearcherBuilder;
use ignore::WalkBuilder;

use crate::context::split_lines;

#[derive(Clone, Debug)]
pub struct Hit {
    pub file: String,
    pub line: u64,
    pub content: String,
    pub context_before: Vec<(u64, String)>,
    pub context_after: Vec<(u64, String)>,
}

#[derive(Clone, Debug)]
pub struct SearchOutput {
    pub fallback: bool,
    pub error: Option<String>,
    pub files_searched: usize,
    pub hits: Vec<Hit>,
}

struct GlobFilter {
    matchers: Vec<(bool, globset::GlobMatcher)>,
}

impl GlobFilter {
    fn from_pattern(pattern: &str) -> Result<Self, String> {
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

    fn matches(&self, path: &Path) -> bool {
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

fn expand_file_pattern(pattern: &str) -> Vec<String> {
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

fn has_hidden_component(path: &Path) -> bool {
    path.components().any(|component| match component {
        Component::Normal(name) => name.to_string_lossy().starts_with('.'),
        _ => false,
    })
}

fn display_path(path: &Path) -> String {
    match std::env::current_dir() {
        Ok(cwd) => path
            .strip_prefix(&cwd)
            .unwrap_or(path)
            .display()
            .to_string(),
        Err(_) => path.display().to_string(),
    }
}

fn attach_context(path: &Path, hits: &mut [Hit], context_lines: usize) {
    if context_lines == 0 || hits.is_empty() {
        return;
    }
    let Ok(data) = fs::read(path) else {
        return;
    };
    let Ok(text) = String::from_utf8(data) else {
        return;
    };
    let lines = split_lines(&text);
    let total = lines.len();
    for hit in hits.iter_mut() {
        let line_num = hit.line as usize;
        if line_num == 0 {
            continue;
        }
        let start_idx = line_num.saturating_sub(context_lines + 1);
        let end_idx = (line_num + context_lines).min(total);
        let before_end = line_num.saturating_sub(1);
        hit.context_before = (start_idx..before_end)
            .filter_map(|index| {
                lines
                    .get(index)
                    .map(|line| ((index + 1) as u64, line.trim_end().to_string()))
            })
            .collect();
        hit.context_after = (line_num..end_idx)
            .filter_map(|index| {
                lines
                    .get(index)
                    .map(|line| ((index + 1) as u64, line.trim_end().to_string()))
            })
            .collect();
    }
}

fn search_file(
    matcher: &grep_regex::RegexMatcher,
    path: &Path,
    limit: usize,
    context_lines: usize,
) -> Vec<Hit> {
    if limit == 0 {
        return Vec::new();
    }
    let mut searcher = SearcherBuilder::new().line_number(true).build();
    let mut found: Vec<(u64, String)> = Vec::new();
    let outcome = searcher.search_path(
        matcher,
        path,
        UTF8(|line_number, line| {
            if found.len() >= limit {
                return Ok(false);
            }
            found.push((line_number, line.trim_end().to_string()));
            Ok(found.len() < limit)
        }),
    );
    if outcome.is_err() {
        return Vec::new();
    }
    let mut hits: Vec<Hit> = found
        .into_iter()
        .map(|(line, content)| Hit {
            file: display_path(path),
            line,
            content,
            context_before: Vec::new(),
            context_after: Vec::new(),
        })
        .collect();
    attach_context(path, &mut hits, context_lines);
    hits
}

fn candidate_files(root: &Path, globs: &GlobFilter) -> Vec<PathBuf> {
    let mut files = Vec::new();
    if root.is_file() {
        if !has_hidden_component(root) && globs.matches(root) {
            files.push(root.to_path_buf());
        }
        return files;
    }
    let walker = WalkBuilder::new(root)
        .hidden(true)
        .git_ignore(true)
        .git_global(true)
        .git_exclude(true)
        .ignore(true)
        .parents(true)
        .build();
    for entry in walker {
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
    files
}

pub fn grep_search(
    pattern: &str,
    path: &str,
    regex_mode: bool,
    ignore_case: bool,
    file_pattern: &str,
    max_results: usize,
    context_lines: usize,
) -> SearchOutput {
    if regex_mode && RegexMatcherBuilder::new().build(pattern).is_err() {
        return SearchOutput {
            fallback: true,
            error: None,
            files_searched: 0,
            hits: Vec::new(),
        };
    }
    let needle = if regex_mode {
        pattern.to_string()
    } else {
        regex::escape(pattern)
    };
    let matcher = match RegexMatcherBuilder::new()
        .case_insensitive(ignore_case)
        .build(&needle)
    {
        Ok(matcher) => matcher,
        Err(err) => {
            return SearchOutput {
                fallback: false,
                error: Some(err.to_string()),
                files_searched: 0,
                hits: Vec::new(),
            };
        }
    };
    let globs = match GlobFilter::from_pattern(file_pattern) {
        Ok(globs) => globs,
        Err(err) => {
            return SearchOutput {
                fallback: false,
                error: Some(err),
                files_searched: 0,
                hits: Vec::new(),
            };
        }
    };
    let root = PathBuf::from(path);
    if !root.exists() {
        return SearchOutput {
            fallback: false,
            error: Some(format!("Path does not exist: {path}")),
            files_searched: 0,
            hits: Vec::new(),
        };
    }
    let files = candidate_files(&root, &globs);
    let mut hits = Vec::new();
    let mut files_searched = 0usize;
    for file in files {
        if hits.len() >= max_results {
            break;
        }
        files_searched += 1;
        let room = max_results.saturating_sub(hits.len());
        hits.extend(search_file(&matcher, &file, room, context_lines));
    }
    SearchOutput {
        fallback: false,
        error: None,
        files_searched,
        hits,
    }
}
