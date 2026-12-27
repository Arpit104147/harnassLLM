//! Pictures and files that come into the window from outside: pasted from the clipboard or dropped on it.
//!
//! WebKitGTK, the web engine on Linux, hands the page neither a picture from the clipboard nor a file, and a
//! window of Tauri keeps dropped files on every system. So the window fetches them, and the page asks for them.
//! The page never names a file itself: it only gets what the user has just pasted or dropped.

use serde::Serialize;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use tauri::ipc::Response;
use tauri::{AppHandle, State};

/// All of a file goes through the memory of the page, so larger ones are refused.
const LARGEST: u64 = 100 * 1024 * 1024;

#[derive(Default)]
pub struct FromOutside {
    dropped: Mutex<Vec<PathBuf>>,
    /// What the page has not fetched yet
    waiting: Mutex<Vec<Option<Vec<u8>>>>,
}

/// One file for the page. It fetches the content by the number of the file in the list.
#[derive(Serialize, Debug, PartialEq)]
pub struct Arrived {
    name: String,
    /// Why there is no content
    problem: String,
}

struct Content {
    name: String,
    bytes: Result<Vec<u8>, String>,
}

impl FromOutside {
    pub fn drop_files(&self, paths: &[PathBuf]) {
        if let Ok(mut dropped) = self.dropped.lock() {
            *dropped = paths.to_vec();
        }
    }

    fn keep(&self, contents: Vec<Content>) -> Vec<Arrived> {
        let mut list = Vec::new();
        let mut waiting = Vec::new();
        for Content { name, bytes } in contents {
            let (bytes, problem) = match bytes {
                Ok(bytes) => (Some(bytes), String::new()),
                Err(problem) => (None, problem),
            };
            waiting.push(bytes);
            list.push(Arrived { name, problem });
        }
        if let Ok(mut now) = self.waiting.lock() {
            *now = waiting;
        }
        list
    }

    fn take(&self, number: usize) -> Option<Vec<u8>> {
        self.waiting.lock().ok()?.get_mut(number)?.take()
    }
}

fn read(path: &Path) -> Content {
    let name = path.file_name().unwrap_or(path.as_os_str()).to_string_lossy().into_owned();
    let bytes = match fs::metadata(path) {
        Ok(facts) if facts.is_dir() => Err("This is a folder. Choose the files in it.".to_string()),
        Ok(facts) if facts.len() > LARGEST => Err("This file is larger than 100 MB.".to_string()),
        Ok(_) => fs::read(path).map_err(|err| err.to_string()),
        Err(err) => Err(err.to_string()),
    };
    Content { name, bytes }
}

/// The files that were just dropped on the window.
#[tauri::command(async)]
pub fn dropped_files(outside: State<'_, FromOutside>) -> Vec<Arrived> {
    let paths = outside.dropped.lock().map(|mut paths| std::mem::take(&mut *paths)).unwrap_or_default();
    outside.keep(paths.iter().map(|path| read(path)).collect())
}

/// The picture or the files in the clipboard. Only Linux needs this: elsewhere the page gets them itself.
#[tauri::command(async)]
pub fn pasted_files(app: AppHandle, outside: State<'_, FromOutside>) -> Vec<Arrived> {
    outside.keep(from_clipboard(&app))
}

/// The content of one of the files in the last list, once.
#[tauri::command(async)]
pub fn file_content(number: usize, outside: State<'_, FromOutside>) -> Result<Response, String> {
    outside.take(number).map(Response::new).ok_or_else(|| "This file is no longer there.".to_string())
}

#[cfg(not(target_os = "linux"))]
fn from_clipboard(_app: &AppHandle) -> Vec<Content> {
    Vec::new()
}

#[cfg(target_os = "linux")]
fn from_clipboard(app: &AppHandle) -> Vec<Content> {
    use std::sync::mpsc;
    use std::time::Duration;

    let (tell, answer) = mpsc::channel();
    // GTK may only be used by the thread of the window
    let asked = app.run_on_main_thread(move || {
        let clipboard = gtk::Clipboard::get(&gtk::gdk::SELECTION_CLIPBOARD);
        clipboard.request_uris(move |clipboard, addresses| {
            let paths: Vec<PathBuf> = addresses.iter().filter_map(|at| path_of(at.as_str())).collect();
            if !paths.is_empty() {
                let _ = tell.send((paths, None));
                return;
            }
            clipboard.request_image(move |_, picture| {
                let png = picture.map(|p| p.save_to_bufferv("png", &[]).map_err(|err| err.to_string()));
                let _ = tell.send((Vec::new(), png));
            });
        });
    });
    if asked.is_err() {
        return Vec::new();
    }
    // The program the picture comes from has to answer, and it can be busy
    match answer.recv_timeout(Duration::from_secs(10)) {
        Ok((_, Some(bytes))) => vec![Content { name: "Pasted picture.png".to_string(), bytes }],
        Ok((paths, None)) => paths.iter().map(|path| read(path)).collect(),
        Err(_) => Vec::new(),
    }
}

#[cfg(target_os = "linux")]
fn path_of(address: &str) -> Option<PathBuf> {
    gtk::glib::filename_from_uri(address).ok().map(|(path, _)| path)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_page_gets_what_was_dropped_and_each_content_once() {
        let folder = std::env::temp_dir().join(format!("harnass-files-{}", std::process::id()));
        fs::create_dir_all(folder.join("sub")).unwrap();
        fs::write(folder.join("a b.png"), b"picture").unwrap();
        let outside = FromOutside::default();
        outside.drop_files(&[folder.join("a b.png"), folder.join("sub"), folder.join("gone.txt")]);
        let paths = std::mem::take(&mut *outside.dropped.lock().unwrap());
        let list = outside.keep(paths.iter().map(|path| read(path)).collect());
        assert_eq!(list[0], Arrived { name: "a b.png".into(), problem: String::new() });
        assert_eq!(list[1].problem, "This is a folder. Choose the files in it.");
        assert!(list[2].name == "gone.txt" && !list[2].problem.is_empty());
        assert_eq!(outside.take(0).as_deref(), Some(&b"picture"[..]));
        assert_eq!((outside.take(0), outside.take(1), outside.take(9)), (None, None, None));
        fs::remove_dir_all(folder).unwrap();
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn addresses_of_files_become_paths() {
        assert_eq!(path_of("file:///home/me/red%20picture.png"), Some(PathBuf::from("/home/me/red picture.png")));
        assert_eq!(path_of("https://example.com/a.png"), None);
    }
}
