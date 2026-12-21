//! Runtime tokenizer loaded from a HuggingFace ``tokenizer.json``.
//!
//! Context estimates use this when the running model exposes its tokenizer
//! file. Callers fall back to the character estimate when load fails.

use std::sync::Mutex;

use tokenizers::Tokenizer;

static TOKENIZER: Mutex<Option<Tokenizer>> = Mutex::new(None);

pub fn load_tokenizer(path: &str) -> Result<(), String> {
    let loaded = Tokenizer::from_file(path).map_err(|err| err.to_string())?;
    let mut slot = TOKENIZER
        .lock()
        .map_err(|_| "tokenizer lock poisoned".to_string())?;
    *slot = Some(loaded);
    Ok(())
}

pub fn clear_tokenizer() {
    if let Ok(mut slot) = TOKENIZER.lock() {
        *slot = None;
    }
}

pub fn tokenizer_loaded() -> bool {
    TOKENIZER.lock().map(|slot| slot.is_some()).unwrap_or(false)
}

pub fn count_tokens(text: &str) -> Result<usize, String> {
    let counted = count_texts(&[text.to_string()])?;
    counted
        .into_iter()
        .next()
        .ok_or_else(|| "tokenizer returned no count".to_string())
}

pub fn count_texts(texts: &[String]) -> Result<Vec<usize>, String> {
    let slot = TOKENIZER
        .lock()
        .map_err(|_| "tokenizer lock poisoned".to_string())?;
    let tokenizer = slot
        .as_ref()
        .ok_or_else(|| "tokenizer is not loaded".to_string())?;
    let mut counts = Vec::with_capacity(texts.len());
    for text in texts {
        let encoding = tokenizer
            .encode(text.as_str(), false)
            .map_err(|err| err.to_string())?;
        counts.push(encoding.len());
    }
    Ok(counts)
}
