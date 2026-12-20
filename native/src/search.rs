//! Repository search using the same crates as ripgrep.
//!
//! Hidden paths and gitignore rules are skipped. Patterns the Rust regex
//! engine cannot compile are reported so Python can scan them instead.

use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Mutex;

use grep_regex::RegexMatcherBuilder;
use grep_searcher::sinks::UTF8;
use grep_searcher::SearcherBuilder;

use crate::context::split_lines;
use crate::walk::{candidate_files, display_path_from, GlobFilter};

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
    searcher: &mut grep_searcher::Searcher,
    matcher: &grep_regex::RegexMatcher,
    path: &Path,
    limit: usize,
    context_lines: usize,
    cwd: Option<&Path>,
) -> Vec<Hit> {
    if limit == 0 {
        return Vec::new();
    }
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
    let file = display_path_from(cwd, path);
    let mut hits: Vec<Hit> = found
        .into_iter()
        .map(|(line, content)| Hit {
            file: file.clone(),
            line,
            content,
            context_before: Vec::new(),
            context_after: Vec::new(),
        })
        .collect();
    attach_context(path, &mut hits, context_lines);
    hits
}

fn worker_count(files: usize) -> usize {
    let cpus = std::thread::available_parallelism()
        .map(|count| count.get())
        .unwrap_or(1);
    cpus.min(8).min(files.max(1))
}

fn search_sorted(
    matcher: &grep_regex::RegexMatcher,
    files: &[PathBuf],
    max_results: usize,
    context_lines: usize,
    cwd: Option<&Path>,
) -> (usize, Vec<Hit>) {
    if files.is_empty() || max_results == 0 {
        return (0, Vec::new());
    }
    let workers = worker_count(files.len());
    if workers <= 1 || files.len() < 8 {
        let mut searcher = SearcherBuilder::new().line_number(true).build();
        let mut hits = Vec::new();
        let mut files_searched = 0usize;
        for file in files {
            if hits.len() >= max_results {
                break;
            }
            files_searched += 1;
            let room = max_results.saturating_sub(hits.len());
            hits.extend(search_file(
                &mut searcher,
                matcher,
                file,
                room,
                context_lines,
                cwd,
            ));
        }
        return (files_searched, hits);
    }

    // Search ordered batches in parallel, then keep path order. A later batch
    // starts only while the result cap still has room, so a common pattern
    // does not scan the rest of the tree.
    let batch = workers.saturating_mul(8).max(8);
    let mut hits = Vec::new();
    let mut files_searched = 0usize;
    for chunk in files.chunks(batch) {
        if hits.len() >= max_results {
            break;
        }
        let next = AtomicUsize::new(0);
        let searched = AtomicUsize::new(0);
        let found: Mutex<Vec<(usize, Vec<Hit>)>> = Mutex::new(Vec::new());
        std::thread::scope(|scope| {
            let next = &next;
            let searched = &searched;
            let found = &found;
            for _ in 0..workers.min(chunk.len()) {
                scope.spawn(move || {
                    let mut searcher = SearcherBuilder::new().line_number(true).build();
                    loop {
                        let index = next.fetch_add(1, Ordering::Relaxed);
                        if index >= chunk.len() {
                            break;
                        }
                        searched.fetch_add(1, Ordering::Relaxed);
                        let file_hits = search_file(
                            &mut searcher,
                            matcher,
                            &chunk[index],
                            max_results,
                            context_lines,
                            cwd,
                        );
                        if !file_hits.is_empty() {
                            found.lock().expect("search hits").push((index, file_hits));
                        }
                    }
                });
            }
        });
        files_searched += searched.load(Ordering::Relaxed);
        let mut batch_hits = found.into_inner().expect("search hits");
        batch_hits.sort_by_key(|(index, _)| *index);
        for (_, file_hits) in batch_hits {
            let room = max_results.saturating_sub(hits.len());
            if room == 0 {
                break;
            }
            hits.extend(file_hits.into_iter().take(room));
        }
    }
    (files_searched, hits)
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
    let files = candidate_files(&root, &globs, true);
    let cwd = std::env::current_dir().ok();
    let (files_searched, hits) = search_sorted(
        &matcher,
        &files,
        max_results,
        context_lines,
        cwd.as_deref(),
    );
    SearchOutput {
        fallback: false,
        error: None,
        files_searched,
        hits,
    }
}
