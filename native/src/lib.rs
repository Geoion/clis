//! PyO3 entry points for CLIS search, listing, and context packing.

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

use context::{CompactStep, MicroMessage};

mod context;
mod edit;
mod read;
mod replace;
mod search;
mod tokenizer;
mod walk;

/// Read one field from a dict or from an object attribute.
///
/// Python packing passes dicts. PyO3's derived extractor only reads attributes,
/// which is why a dict used to fail with ``'dict' object has no attribute 'role'``.
fn field<'py>(ob: &Bound<'py, PyAny>, key: &str) -> PyResult<Bound<'py, PyAny>> {
    if let Ok(dict) = ob.downcast::<PyDict>() {
        return dict
            .get_item(key)?
            .ok_or_else(|| pyo3::exceptions::PyKeyError::new_err(format!("missing field {key}")));
    }
    ob.getattr(key)
}

fn optional_field<'py>(ob: &Bound<'py, PyAny>, key: &str) -> PyResult<Option<Bound<'py, PyAny>>> {
    if let Ok(dict) = ob.downcast::<PyDict>() {
        return dict.get_item(key);
    }
    match ob.getattr(key) {
        Ok(value) => Ok(Some(value)),
        Err(_) => Ok(None),
    }
}

struct MicroIn {
    role: String,
    content: String,
    name: String,
    stub: bool,
    path: String,
    success: Option<bool>,
}

impl<'py> FromPyObject<'py> for MicroIn {
    fn extract_bound(ob: &Bound<'py, PyAny>) -> PyResult<Self> {
        let success = match optional_field(ob, "success")? {
            Some(value) if !value.is_none() => Some(value.extract::<bool>()?),
            _ => None,
        };
        let name = match optional_field(ob, "name")? {
            Some(value) if !value.is_none() => value.extract::<String>()?,
            _ => String::new(),
        };
        let path = match optional_field(ob, "path")? {
            Some(value) if !value.is_none() => value.extract::<String>()?,
            _ => String::new(),
        };
        let stub = match optional_field(ob, "stub")? {
            Some(value) if !value.is_none() => value.extract::<bool>()?,
            _ => false,
        };
        Ok(Self {
            role: field(ob, "role")?.extract()?,
            content: field(ob, "content")?.extract()?,
            name,
            stub,
            path,
            success,
        })
    }
}

struct RoleContent {
    role: String,
    content: String,
}

impl<'py> FromPyObject<'py> for RoleContent {
    fn extract_bound(ob: &Bound<'py, PyAny>) -> PyResult<Self> {
        Ok(Self {
            role: field(ob, "role")?.extract()?,
            content: field(ob, "content")?.extract()?,
        })
    }
}

fn micro_from(messages: Vec<MicroIn>) -> Vec<MicroMessage> {
    messages
        .into_iter()
        .map(|message| MicroMessage {
            role: message.role,
            content: message.content,
            name: message.name,
            stub: message.stub,
            path: message.path,
            success: message.success,
        })
        .collect()
}

fn sequence_to_py<'py>(py: Python<'py>, sequence: &[CompactStep]) -> PyResult<Bound<'py, PyList>> {
    let list = PyList::empty(py);
    for step in sequence {
        let item = PyDict::new(py);
        match step {
            CompactStep::Copy(index) => {
                item.set_item("kind", "copy")?;
                item.set_item("index", index)?;
            }
            CompactStep::Summary(content) => {
                item.set_item("kind", "summary")?;
                item.set_item("content", content)?;
            }
        }
        list.append(item)?;
    }
    Ok(list)
}

fn actions_to_py<'py>(
    py: Python<'py>,
    actions: &[context::MicroAction],
) -> PyResult<Bound<'py, PyList>> {
    let list = PyList::empty(py);
    for action in actions {
        let item = PyDict::new(py);
        item.set_item("index", action.index)?;
        item.set_item("recent", action.recent)?;
        item.set_item("tool_name", &action.tool_name)?;
        item.set_item("path", &action.path)?;
        item.set_item("success", action.success)?;
        item.set_item("body", &action.body)?;
        list.append(item)?;
    }
    Ok(list)
}

#[pyfunction]
#[pyo3(signature = (text, head_lines=40, tail_lines=15, max_chars=2000))]
fn head_tail(text: &str, head_lines: usize, tail_lines: usize, max_chars: usize) -> String {
    context::head_tail(text, head_lines, tail_lines, max_chars)
}

#[pyfunction]
#[pyo3(signature = (pattern, path, regex=false, ignore_case=false, file_pattern="*", max_results=100, context_lines=0))]
fn grep_search<'py>(
    py: Python<'py>,
    pattern: &str,
    path: &str,
    regex: bool,
    ignore_case: bool,
    file_pattern: &str,
    max_results: usize,
    context_lines: usize,
) -> PyResult<Bound<'py, PyDict>> {
    let found = search::grep_search(
        pattern,
        path,
        regex,
        ignore_case,
        file_pattern,
        max_results,
        context_lines,
    );
    let dict = PyDict::new(py);
    dict.set_item("fallback", found.fallback)?;
    dict.set_item("error", found.error)?;
    dict.set_item("files_searched", found.files_searched)?;
    let results = PyList::empty(py);
    for hit in found.hits {
        let item = PyDict::new(py);
        item.set_item("file", hit.file)?;
        item.set_item("line", hit.line)?;
        item.set_item("content", hit.content)?;
        let before = PyList::empty(py);
        for (line, content) in hit.context_before {
            before.append((line, content))?;
        }
        let after = PyList::empty(py);
        for (line, content) in hit.context_after {
            after.append((line, content))?;
        }
        item.set_item("context_before", before)?;
        item.set_item("context_after", after)?;
        results.append(item)?;
    }
    dict.set_item("results", results)?;
    Ok(dict)
}

#[pyfunction]
#[pyo3(signature = (path, pattern="*", recursive=false, max_files=400))]
fn list_files<'py>(
    py: Python<'py>,
    path: &str,
    pattern: &str,
    recursive: bool,
    max_files: usize,
) -> PyResult<Bound<'py, PyDict>> {
    let listed = walk::list_files(path, pattern, recursive, max_files);
    let dict = PyDict::new(py);
    dict.set_item("error", listed.error)?;
    dict.set_item("files", listed.files)?;
    dict.set_item("total", listed.total)?;
    dict.set_item("truncated", listed.truncated)?;
    Ok(dict)
}

#[pyfunction]
fn plan_microcompact<'py>(
    py: Python<'py>,
    messages: Vec<MicroIn>,
    quality_chars: usize,
    keep_recent: usize,
    tool_stub_chars: usize,
) -> PyResult<Bound<'py, PyList>> {
    let planned = context::plan_microcompact(
        &micro_from(messages),
        quality_chars,
        keep_recent,
        tool_stub_chars,
    );
    actions_to_py(py, &planned)
}

#[pyfunction]
fn zero_call_compact<'py>(
    py: Python<'py>,
    messages: Vec<RoleContent>,
    task_text: &str,
    tail_messages: usize,
) -> PyResult<Bound<'py, PyList>> {
    let pairs: Vec<(&str, &str)> = messages
        .iter()
        .map(|message| (message.role.as_str(), message.content.as_str()))
        .collect();
    let sequence = context::compact_sequence(&pairs, task_text, tail_messages);
    sequence_to_py(py, &sequence)
}

#[pyfunction]
fn clear_walk_cache() {
    walk::clear_walk_cache();
}

#[pyfunction]
fn walk_cache_hits() -> u64 {
    walk::walk_cache_hits()
}

#[pyfunction]
fn load_tokenizer(path: &str) -> PyResult<()> {
    tokenizer::load_tokenizer(path).map_err(pyo3::exceptions::PyValueError::new_err)
}

#[pyfunction]
fn clear_tokenizer() {
    tokenizer::clear_tokenizer();
}

#[pyfunction]
fn tokenizer_loaded() -> bool {
    tokenizer::tokenizer_loaded()
}

#[pyfunction]
fn count_tokens(text: &str) -> PyResult<usize> {
    tokenizer::count_tokens(text).map_err(pyo3::exceptions::PyValueError::new_err)
}

#[pyfunction]
fn count_texts(texts: Vec<String>) -> PyResult<Vec<usize>> {
    tokenizer::count_texts(&texts).map_err(pyo3::exceptions::PyValueError::new_err)
}

#[pyfunction]
#[pyo3(signature = (path, max_lines=-1, quality_chars=32768, default_lines=400))]
fn read_text_window<'py>(
    py: Python<'py>,
    path: &str,
    max_lines: i64,
    quality_chars: usize,
    default_lines: usize,
) -> PyResult<Bound<'py, PyDict>> {
    let window = read::read_text_window(path, max_lines, quality_chars, default_lines);
    let dict = PyDict::new(py);
    dict.set_item("content", window.content)?;
    dict.set_item("truncated", window.truncated)?;
    dict.set_item("error", window.error)?;
    Ok(dict)
}

#[pyfunction]
fn match_span<'py>(
    py: Python<'py>,
    original: &str,
    old_content: &str,
) -> PyResult<Bound<'py, PyDict>> {
    let found = edit::match_span(original, old_content);
    let dict = PyDict::new(py);
    dict.set_item("status", found.status)?;
    dict.set_item("span", found.span)?;
    Ok(dict)
}

#[pyfunction]
#[pyo3(signature = (pattern, replacement, path, file_pattern="*", regex=false, ignore_case=false, dry_run=false, max_files=100))]
fn replace_in_files<'py>(
    py: Python<'py>,
    pattern: &str,
    replacement: &str,
    path: &str,
    file_pattern: &str,
    regex: bool,
    ignore_case: bool,
    dry_run: bool,
    max_files: usize,
) -> PyResult<Bound<'py, PyDict>> {
    let replaced = replace::replace_in_files(
        pattern,
        replacement,
        path,
        file_pattern,
        regex,
        ignore_case,
        dry_run,
        max_files,
    );
    let dict = PyDict::new(py);
    dict.set_item("error", replaced.error)?;
    dict.set_item("fallback", replaced.fallback)?;
    dict.set_item("files_modified", replaced.files_modified)?;
    dict.set_item("total_replacements", replaced.total_replacements)?;
    dict.set_item("skipped_files", replaced.skipped_files)?;
    let modified = PyList::empty(py);
    for item in replaced.modified_files {
        let row = PyDict::new(py);
        row.set_item("path", item.path)?;
        row.set_item("replacements", item.replacements)?;
        row.set_item("preview", item.preview)?;
        modified.append(row)?;
    }
    dict.set_item("modified_files", modified)?;
    Ok(dict)
}

#[pyfunction]
fn local_stage<'py>(
    py: Python<'py>,
    messages: Vec<MicroIn>,
    task_text: &str,
    tail_messages: usize,
    quality_chars: usize,
    keep_recent: usize,
    tool_stub_chars: usize,
) -> PyResult<Bound<'py, PyDict>> {
    let stored = micro_from(messages);
    let actions = context::plan_microcompact(&stored, quality_chars, keep_recent, tool_stub_chars);
    let pairs: Vec<(&str, &str)> = stored
        .iter()
        .map(|message| (message.role.as_str(), message.content.as_str()))
        .collect();
    let sequence = context::compact_sequence(&pairs, task_text, tail_messages);
    let dict = PyDict::new(py);
    dict.set_item("actions", actions_to_py(py, &actions)?)?;
    dict.set_item("sequence", sequence_to_py(py, &sequence)?)?;
    Ok(dict)
}

#[pymodule]
fn clis_native(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(head_tail, module)?)?;
    module.add_function(wrap_pyfunction!(grep_search, module)?)?;
    module.add_function(wrap_pyfunction!(list_files, module)?)?;
    module.add_function(wrap_pyfunction!(plan_microcompact, module)?)?;
    module.add_function(wrap_pyfunction!(zero_call_compact, module)?)?;
    module.add_function(wrap_pyfunction!(local_stage, module)?)?;
    module.add_function(wrap_pyfunction!(clear_walk_cache, module)?)?;
    module.add_function(wrap_pyfunction!(walk_cache_hits, module)?)?;
    module.add_function(wrap_pyfunction!(load_tokenizer, module)?)?;
    module.add_function(wrap_pyfunction!(clear_tokenizer, module)?)?;
    module.add_function(wrap_pyfunction!(tokenizer_loaded, module)?)?;
    module.add_function(wrap_pyfunction!(count_tokens, module)?)?;
    module.add_function(wrap_pyfunction!(count_texts, module)?)?;
    module.add_function(wrap_pyfunction!(read_text_window, module)?)?;
    module.add_function(wrap_pyfunction!(match_span, module)?)?;
    module.add_function(wrap_pyfunction!(replace_in_files, module)?)?;
    Ok(())
}
