//! Ignore-aware search and replace across a file tree.

use std::fs;
use std::path::{Path, PathBuf};

use regex::{Regex, RegexBuilder};

use crate::walk::{candidate_files, display_path_from, has_hidden_component, GlobFilter};

pub struct ModifiedFile {
    pub path: String,
    pub replacements: usize,
    pub preview: String,
}

pub struct ReplaceOutput {
    pub fallback: bool,
    pub error: Option<String>,
    pub files_modified: usize,
    pub total_replacements: usize,
    pub skipped_files: usize,
    pub modified_files: Vec<ModifiedFile>,
}

fn preview_change(original: &str, modified: &str, max_length: usize) -> String {
    for (orig_line, mod_line) in original.lines().zip(modified.lines()) {
        if orig_line != mod_line {
            let orig: String = orig_line.chars().take(max_length).collect();
            let next: String = mod_line.chars().take(max_length).collect();
            let mut preview = format!("{orig} → {next}");
            if orig_line.chars().count() > max_length || mod_line.chars().count() > max_length {
                preview.push_str("...");
            }
            return preview;
        }
    }
    String::new()
}

fn python_replacement(replacement: &str) -> String {
    let mut out = String::new();
    let chars: Vec<char> = replacement.chars().collect();
    let mut index = 0usize;
    while index < chars.len() {
        let current = chars[index];
        if current == '\\' && index + 1 < chars.len() {
            let next = chars[index + 1];
            if next == '\\' {
                out.push('\\');
                index += 2;
                continue;
            }
            if next == 'n' {
                out.push('\n');
                index += 2;
                continue;
            }
            if next == 't' {
                out.push('\t');
                index += 2;
                continue;
            }
            if next == 'r' {
                out.push('\r');
                index += 2;
                continue;
            }
            if next.is_ascii_digit() {
                let mut digits = String::new();
                let mut cursor = index + 1;
                while cursor < chars.len() && chars[cursor].is_ascii_digit() && digits.len() < 2 {
                    digits.push(chars[cursor]);
                    cursor += 1;
                }
                out.push('$');
                out.push_str(&digits);
                index = cursor;
                continue;
            }
            if next == 'g' && index + 2 < chars.len() && chars[index + 2] == '<' {
                if let Some(end) = chars[index + 3..].iter().position(|ch| *ch == '>') {
                    let name: String = chars[index + 3..index + 3 + end].iter().collect();
                    out.push_str(&format!("${{{name}}}"));
                    index = index + 3 + end + 1;
                    continue;
                }
            }
        }
        if current == '$' {
            out.push_str("$$");
        } else {
            out.push(current);
        }
        index += 1;
    }
    out
}

fn compile_pattern(pattern: &str, regex_mode: bool, ignore_case: bool) -> Result<Regex, String> {
    let needle = if regex_mode {
        pattern.to_string()
    } else {
        regex::escape(pattern)
    };
    RegexBuilder::new(&needle)
        .case_insensitive(ignore_case)
        .build()
        .map_err(|err| err.to_string())
}

fn display_path(path: &Path) -> String {
    let cwd = std::env::current_dir().ok();
    display_path_from(cwd.as_deref(), path)
}

fn read_python_text(path: &Path) -> Result<String, ()> {
    let bytes = fs::read(path).map_err(|_| ())?;
    let text = String::from_utf8(bytes).map_err(|_| ())?;
    Ok(text.replace("\r\n", "\n").replace('\r', "\n"))
}

fn skip_walk_path(path: &Path) -> bool {
    has_hidden_component(path)
        || path.components().any(|component| {
            matches!(
                component.as_os_str().to_str(),
                Some("node_modules" | "__pycache__" | ".venv" | "venv" | "dist" | "build")
            )
        })
}

pub fn replace_in_files(
    pattern: &str,
    replacement: &str,
    path: &str,
    file_pattern: &str,
    regex_mode: bool,
    ignore_case: bool,
    dry_run: bool,
    max_files: usize,
) -> ReplaceOutput {
    let compiled = match compile_pattern(pattern, regex_mode, ignore_case) {
        Ok(compiled) => compiled,
        Err(err) => {
            return ReplaceOutput {
                fallback: false,
                error: Some(err),
                files_modified: 0,
                total_replacements: 0,
                skipped_files: 0,
                modified_files: Vec::new(),
            };
        }
    };
    let globs = match GlobFilter::from_pattern(file_pattern) {
        Ok(globs) => globs,
        Err(err) => {
            return ReplaceOutput {
                fallback: false,
                error: Some(err),
                files_modified: 0,
                total_replacements: 0,
                skipped_files: 0,
                modified_files: Vec::new(),
            };
        }
    };
    let root = PathBuf::from(path);
    if !root.exists() {
        return ReplaceOutput {
            fallback: false,
            error: Some(format!("Path does not exist: {path}")),
            files_modified: 0,
            total_replacements: 0,
            skipped_files: 0,
            modified_files: Vec::new(),
        };
    }
    let files = if root.is_file() {
        vec![root]
    } else {
        candidate_files(&root, &globs, true)
    };
    let scan_limit = max_files.saturating_add(100);
    let rust_replacement = python_replacement(replacement);
    let mut modified_files = Vec::new();
    let mut total_replacements = 0usize;
    let mut skipped_files = 0usize;
    for file_path in files.into_iter().take(scan_limit) {
        if !file_path.is_file() {
            continue;
        }
        // Directory walks already skip hidden paths. An explicit file path
        // still follows the Python skip for hidden names.
        if skip_walk_path(&file_path) {
            continue;
        }
        let original = match read_python_text(&file_path) {
            Ok(text) => text,
            Err(_) => {
                skipped_files += 1;
                continue;
            }
        };
        let count = compiled.find_iter(&original).count();
        if count == 0 {
            continue;
        }
        if modified_files.len() >= max_files {
            skipped_files += 1;
            continue;
        }
        let new_content = compiled
            .replace_all(&original, rust_replacement.as_str())
            .into_owned();
        if !dry_run && fs::write(&file_path, new_content.as_bytes()).is_err() {
            skipped_files += 1;
            continue;
        }
        modified_files.push(ModifiedFile {
            path: display_path(&file_path),
            replacements: count,
            preview: preview_change(&original, &new_content, 80),
        });
        total_replacements += count;
    }
    ReplaceOutput {
        fallback: false,
        error: None,
        files_modified: modified_files.len(),
        total_replacements,
        skipped_files,
        modified_files,
    }
}
