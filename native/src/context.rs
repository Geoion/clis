//! Head/tail truncation and zero-call conversation compaction.
//!
//! These match the Python implementations in ``context_pack`` and ``transcript``.

use std::collections::HashSet;

#[derive(Clone, Debug)]
pub struct MicroMessage {
    pub role: String,
    pub content: String,
    pub name: String,
    pub stub: bool,
    pub path: String,
    pub success: Option<bool>,
}

#[derive(Clone, Debug)]
pub struct MicroAction {
    pub index: usize,
    pub recent: bool,
    pub tool_name: String,
    pub path: String,
    pub success: Option<bool>,
    pub body: String,
}

#[derive(Clone, Debug)]
pub enum CompactStep {
    Copy(usize),
    Summary(String),
}

pub fn char_len(text: &str) -> usize {
    if text.is_ascii() {
        text.len()
    } else {
        text.chars().count()
    }
}

fn take_chars(text: &str, count: usize) -> &str {
    if count == 0 {
        return "";
    }
    match text.char_indices().nth(count) {
        Some((index, _)) => &text[..index],
        None => text,
    }
}

fn is_line_break(ch: char) -> bool {
    matches!(
        ch,
        '\n' | '\r'
            | '\u{0b}'
            | '\u{0c}'
            | '\u{1c}'
            | '\u{1d}'
            | '\u{1e}'
            | '\u{85}'
            | '\u{2028}'
            | '\u{2029}'
    )
}

/// Python ``str.splitlines`` without keeping line breaks.
pub fn split_lines(text: &str) -> Vec<&str> {
    let mut lines = Vec::new();
    let mut start = 0;
    let mut chars = text.char_indices().peekable();
    while let Some((index, ch)) = chars.next() {
        if !is_line_break(ch) {
            continue;
        }
        lines.push(&text[start..index]);
        if ch == '\r' {
            if let Some((_, '\n')) = chars.peek().copied() {
                let (next, _) = chars.next().unwrap();
                start = next + 1;
                continue;
            }
        }
        start = index + ch.len_utf8();
    }
    if start < text.len() {
        lines.push(&text[start..]);
    }
    lines
}

fn is_error_line(line: &str) -> bool {
    let lower = line.to_lowercase();
    ["error", "traceback", "exception", "failed"]
        .iter()
        .any(|token| lower.contains(token))
}

pub fn head_tail(text: &str, head_lines: usize, tail_lines: usize, max_chars: usize) -> String {
    if text.len() <= max_chars || char_len(text) <= max_chars {
        return text.to_string();
    }
    let lines = split_lines(text);
    let error_lines: Vec<&str> = lines
        .iter()
        .copied()
        .filter(|line| is_error_line(line))
        .take(8)
        .collect();
    let mut parts: Vec<&str> = lines.iter().copied().take(head_lines).collect();
    if !error_lines.is_empty() {
        parts.push("...");
        parts.extend(error_lines);
    }
    if lines.len() > head_lines + tail_lines {
        parts.push("...");
        // Python ``lines[-0:]`` is the whole list because -0 == 0.
        if tail_lines == 0 {
            parts.extend(lines.iter().copied());
        } else {
            let tail_start = lines.len() - tail_lines;
            parts.extend(lines[tail_start..].iter().copied());
        }
    }
    let rendered = parts.join("\n");
    if char_len(&rendered) > max_chars {
        format!("{}\n…", take_chars(&rendered, max_chars))
    } else {
        rendered
    }
}

pub fn plan_microcompact(
    messages: &[MicroMessage],
    quality_chars: usize,
    keep_recent: usize,
    tool_stub_chars: usize,
) -> Vec<MicroAction> {
    let tool_indexes: Vec<usize> = messages
        .iter()
        .enumerate()
        .filter(|(_, message)| message.role == "tool")
        .map(|(index, _)| index)
        .collect();
    let keep_from = tool_indexes.len().saturating_sub(keep_recent);
    let keep: HashSet<usize> = tool_indexes[keep_from..].iter().copied().collect();
    let mut actions = Vec::new();
    for (index, message) in messages.iter().enumerate() {
        if message.role != "tool" || message.stub {
            continue;
        }
        let recent = keep.contains(&index);
        let length = char_len(&message.content);
        if recent && length <= quality_chars {
            continue;
        }
        if !recent && length < tool_stub_chars {
            continue;
        }
        let max_chars = if recent { quality_chars } else { 2000 };
        let tool_name = if message.name.is_empty() {
            "tool".to_string()
        } else {
            message.name.clone()
        };
        actions.push(MicroAction {
            index,
            recent,
            tool_name,
            path: message.path.clone(),
            success: message.success,
            body: head_tail(&message.content, 40, 15, max_chars),
        });
    }
    actions
}

fn summary_text(users: &[String], task_text: &str) -> String {
    let mut lines = vec![
        "Session memory (older turns compacted without a model call).".to_string(),
        "User messages below are copied verbatim.".to_string(),
        String::new(),
    ];
    let task = task_text.trim();
    if !task.is_empty() {
        lines.push(task.to_string());
        lines.push(String::new());
    }
    lines.push("6. All user messages:".to_string());
    for text in users {
        lines.push(text.clone());
        lines.push("---".to_string());
    }
    lines.join("\n").trim().to_string()
}

pub fn compact_sequence(
    messages: &[(&str, &str)],
    task_text: &str,
    tail_messages: usize,
) -> Vec<CompactStep> {
    let mut system = Vec::new();
    let mut rest = Vec::new();
    for (index, (role, _)) in messages.iter().enumerate() {
        if *role == "system" {
            system.push(index);
        } else {
            rest.push(index);
        }
    }
    if rest.len() <= tail_messages {
        return (0..messages.len()).map(CompactStep::Copy).collect();
    }
    let split = rest.len() - tail_messages;
    let head = &rest[..split];
    let tail = &rest[split..];
    let users: Vec<String> = head
        .iter()
        .filter(|index| messages[**index].0 == "user")
        .map(|index| messages[*index].1.trim().to_string())
        .filter(|text| !text.is_empty())
        .collect();
    if users.is_empty() && task_text.trim().is_empty() {
        return (0..messages.len()).map(CompactStep::Copy).collect();
    }
    let mut sequence = Vec::new();
    for index in system {
        sequence.push(CompactStep::Copy(index));
    }
    sequence.push(CompactStep::Summary(summary_text(&users, task_text)));
    for index in tail {
        sequence.push(CompactStep::Copy(*index));
    }
    sequence
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn short_text_is_unchanged() {
        assert_eq!(head_tail("hello", 40, 15, 2000), "hello");
    }

    #[test]
    fn long_text_keeps_error_line() {
        let mut lines: Vec<String> = (0..80).map(|index| format!("line {index}")).collect();
        lines[50] = "Error: boom".to_string();
        let text = format!("{}\n{}", lines.join("\n"), "z".repeat(3000));
        let out = head_tail(&text, 40, 15, 800);
        assert!(out.contains("Error: boom"));
        assert!(out.contains("line 0"));
        assert!(char_len(&out) <= 802);
    }

    #[test]
    fn zero_call_keeps_head_users_and_tail() {
        let mut owned = Vec::new();
        for index in 0..8 {
            owned.push(("user".to_string(), format!("constraint {index}")));
            owned.push(("assistant".to_string(), "ok".to_string()));
        }
        let messages: Vec<(&str, &str)> = owned
            .iter()
            .map(|(role, content)| (role.as_str(), content.as_str()))
            .collect();
        let sequence = compact_sequence(&messages, "goal: ship the fix", 6);
        let summary = sequence.iter().find_map(|step| match step {
            CompactStep::Summary(text) => Some(text),
            CompactStep::Copy(_) => None,
        });
        let summary = summary.expect("summary");
        assert!(summary.contains("constraint 0"));
        assert!(summary.contains("goal: ship the fix"));
        assert!(summary.contains("6. All user messages:"));
        match sequence[sequence.len() - 2] {
            CompactStep::Copy(index) => assert_eq!(messages[index].1, "constraint 7"),
            CompactStep::Summary(_) => panic!("expected the tail user message"),
        }
    }
}
