//! Read a text file window without copying the whole file into Python first.
//!
//! Newlines follow Python text mode: ``\r\n`` and ``\r`` become ``\n``.

use std::fs::File;
use std::io::{BufReader, Read};
use std::path::Path;

pub struct ReadWindow {
    pub content: String,
    pub truncated: bool,
    pub error: Option<String>,
}

fn decode_error(path: &str) -> ReadWindow {
    ReadWindow {
        content: String::new(),
        truncated: false,
        error: Some(format!(
            "File is not a text file or uses unsupported encoding: {path}"
        )),
    }
}

fn read_error(path: &str, err: std::io::Error) -> ReadWindow {
    if err.kind() == std::io::ErrorKind::InvalidData {
        return decode_error(path);
    }
    ReadWindow {
        content: String::new(),
        truncated: false,
        error: Some(format!("Error reading file: {err}")),
    }
}

fn decode_utf8(path: &str, bytes: Vec<u8>) -> Result<String, ReadWindow> {
    String::from_utf8(bytes).map_err(|_| decode_error(path))
}

fn normalize_newlines(text: &str) -> String {
    text.replace("\r\n", "\n").replace('\r', "\n")
}

fn python_splitlines(text: &str) -> Vec<&str> {
    let mut lines = Vec::new();
    let mut start = 0usize;
    let mut index = 0usize;
    while index < text.len() {
        let rest = &text[index..];
        let ending = if rest.starts_with("\r\n") {
            2
        } else if rest.starts_with('\n')
            || rest.starts_with('\r')
            || rest.starts_with('\u{000b}')
            || rest.starts_with('\u{000c}')
            || rest.starts_with('\u{001c}')
            || rest.starts_with('\u{001d}')
            || rest.starts_with('\u{001e}')
            || rest.starts_with('\u{0085}')
            || rest.starts_with('\u{2028}')
            || rest.starts_with('\u{2029}')
        {
            rest.chars().next().map(|ch| ch.len_utf8()).unwrap_or(1)
        } else {
            0
        };
        if ending == 0 {
            index += rest.chars().next().map(|ch| ch.len_utf8()).unwrap_or(1);
            continue;
        }
        lines.push(&text[start..index]);
        index += ending;
        start = index;
    }
    if start < text.len() {
        lines.push(&text[start..]);
    }
    lines
}

/// Read one Python text-mode line. ``Ok(None)`` means EOF with no data.
fn read_universal_line(
    reader: &mut BufReader<File>,
    leftover: &mut Option<u8>,
) -> std::io::Result<Option<Vec<u8>>> {
    let mut buf = Vec::new();
    if let Some(byte) = leftover.take() {
        buf.push(byte);
    }
    let mut byte = [0u8; 1];
    loop {
        match reader.read(&mut byte)? {
            0 => {
                if buf.is_empty() {
                    return Ok(None);
                }
                return Ok(Some(buf));
            }
            _ => match byte[0] {
                b'\n' => return Ok(Some(buf)),
                b'\r' => match reader.read(&mut byte)? {
                    0 => return Ok(Some(buf)),
                    _ if byte[0] == b'\n' => return Ok(Some(buf)),
                    _ => {
                        *leftover = Some(byte[0]);
                        return Ok(Some(buf));
                    }
                },
                other => buf.push(other),
            },
        }
    }
}

fn read_max_lines(path: &Path, display: &str, max_lines: usize) -> ReadWindow {
    let file = match File::open(path) {
        Ok(file) => file,
        Err(err) => return read_error(display, err),
    };
    let mut reader = BufReader::new(file);
    let mut leftover = None;
    let mut lines = Vec::new();
    let mut truncated = false;
    loop {
        if lines.len() >= max_lines {
            match read_universal_line(&mut reader, &mut leftover) {
                Ok(None) => break,
                Ok(Some(_)) => {
                    truncated = true;
                    break;
                }
                Err(err) => return read_error(display, err),
            }
        }
        match read_universal_line(&mut reader, &mut leftover) {
            Ok(None) => break,
            Ok(Some(raw)) => match decode_utf8(display, raw) {
                Ok(text) => lines.push(text),
                Err(window) => return window,
            },
            Err(err) => return read_error(display, err),
        }
    }
    let mut content = lines.join("\n");
    if truncated {
        content.push_str(&format!(
            "\n... (truncated, showing first {max_lines} lines)"
        ));
    }
    ReadWindow {
        content,
        truncated,
        error: None,
    }
}

fn read_full(path: &Path, display: &str, quality_chars: usize, default_lines: usize) -> ReadWindow {
    let mut file = match File::open(path) {
        Ok(file) => file,
        Err(err) => return read_error(display, err),
    };
    let mut bytes = Vec::new();
    if let Err(err) = file.read_to_end(&mut bytes) {
        return read_error(display, err);
    }
    let decoded = match decode_utf8(display, bytes) {
        Ok(text) => text,
        Err(window) => return window,
    };
    let content = normalize_newlines(&decoded);
    if content.chars().count() <= quality_chars {
        return ReadWindow {
            content,
            truncated: false,
            error: None,
        };
    }
    let lines = python_splitlines(&content);
    let kept: Vec<&str> = lines.into_iter().take(default_lines).collect();
    let mut window = kept.join("\n");
    window.push_str(&format!(
        "\n... (truncated, showing first {} lines. Pass max_lines or read a later span to continue.)",
        kept.len()
    ));
    ReadWindow {
        content: window,
        truncated: true,
        error: None,
    }
}

pub fn read_text_window(
    path: &str,
    max_lines: i64,
    quality_chars: usize,
    default_lines: usize,
) -> ReadWindow {
    let target = Path::new(path);
    if max_lines > 0 {
        read_max_lines(target, path, max_lines as usize)
    } else {
        read_full(target, path, quality_chars, default_lines)
    }
}
