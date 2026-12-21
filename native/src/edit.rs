//! Exact and whitespace-aligned span matching for edit_file.

pub struct MatchSpan {
    pub status: String,
    pub span: Option<String>,
}

fn normalize_ws(text: &str) -> String {
    let unified = text.replace("\r\n", "\n").replace('\r', "\n");
    unified
        .split('\n')
        .map(|line| line.trim_end())
        .collect::<Vec<_>>()
        .join("\n")
        .trim_matches('\n')
        .to_string()
}

fn line_ending_len(bytes: &[u8], index: usize) -> usize {
    match bytes.get(index) {
        Some(b'\n') => 1,
        Some(b'\r') => {
            if bytes.get(index + 1) == Some(&b'\n') {
                2
            } else {
                1
            }
        }
        Some(0x0b) | Some(0x0c) | Some(0x1c) | Some(0x1d) | Some(0x1e) => 1,
        _ => 0,
    }
}

fn unicode_line_ending_len(text: &str, index: usize) -> usize {
    let rest = &text[index..];
    if rest.starts_with('\u{0085}') || rest.starts_with('\u{2028}') || rest.starts_with('\u{2029}')
    {
        rest.chars().next().map(|ch| ch.len_utf8()).unwrap_or(0)
    } else {
        0
    }
}

fn split_lines(text: &str, keepends: bool) -> Vec<String> {
    let mut lines = Vec::new();
    let bytes = text.as_bytes();
    let mut start = 0usize;
    let mut index = 0usize;
    while index < text.len() {
        let mut ending = line_ending_len(bytes, index);
        if ending == 0 {
            ending = unicode_line_ending_len(text, index);
        }
        if ending == 0 {
            index += 1;
            continue;
        }
        let end = if keepends { index + ending } else { index };
        lines.push(text[start..end].to_string());
        index += ending;
        start = index;
    }
    if start < text.len() {
        lines.push(text[start..].to_string());
    }
    lines
}

pub fn match_span(original: &str, old_content: &str) -> MatchSpan {
    let count = original.matches(old_content).count();
    if count == 1 {
        return MatchSpan {
            status: "exact".to_string(),
            span: Some(old_content.to_string()),
        };
    }
    if count > 1 {
        return MatchSpan {
            status: "ambiguous".to_string(),
            span: None,
        };
    }
    let target = normalize_ws(old_content);
    if target.is_empty() {
        return MatchSpan {
            status: "missing".to_string(),
            span: None,
        };
    }
    let original_lines = split_lines(original, true);
    let needle_lines = split_lines(old_content, false);
    let width = needle_lines.len().max(1);
    let mut hits = Vec::new();
    if original_lines.len() >= width {
        for index in 0..=original_lines.len() - width {
            let chunk = original_lines[index..index + width].concat();
            if normalize_ws(&chunk) == target {
                hits.push(chunk);
            }
        }
    }
    if hits.len() == 1 {
        return MatchSpan {
            status: "aligned".to_string(),
            span: Some(hits.remove(0)),
        };
    }
    if hits.len() > 1 {
        return MatchSpan {
            status: "whitespace".to_string(),
            span: None,
        };
    }
    MatchSpan {
        status: "missing".to_string(),
        span: None,
    }
}
