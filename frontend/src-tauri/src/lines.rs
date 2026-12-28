//! Reading what the backend prints.

use std::io::{BufRead, Result};

/// Return the next line, or nothing at the end. Letters that are not UTF-8 are replaced: with an error
/// nobody would read on, the pipe would fill up, and the backend would wait for it for ever.
pub fn next_line(from: &mut impl BufRead) -> Result<Option<String>> {
    let mut line = Vec::new();
    let read = from.read_until(b'\n', &mut line)?;
    Ok((read > 0).then(|| String::from_utf8_lossy(&line).trim_end().to_string()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_line_in_other_letters_does_not_end_the_reading() {
        let mut printed: &[u8] = b"first\r\ncaf\xe9 is not there\n\nlast";
        let mut seen = Vec::new();
        while let Some(line) = next_line(&mut printed).unwrap() {
            seen.push(line);
        }
        assert_eq!(seen, ["first", "caf\u{fffd} is not there", "", "last"]);
    }
}
