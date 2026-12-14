//! MathCAT, the math reader NVDA uses, behind a C interface. source/libmathcat_py.py loads it with
//! ctypes and offers NVDA the functions of MathCATForPython's libmathcat_py module, which is built for
//! one Python version where a library loaded this way serves any.
//!
//! Every function returns a string, which the caller frees with linda_mathcat_free, and sets *status:
//! STATUS_OK when the call succeeded and the string is its result, empty for a call that returns
//! nothing; STATUS_ERROR when MathCAT returned an error, and STATUS_PANIC when it panicked, and the
//! string says what went wrong. Strings in either direction are UTF-8. Like MathCAT itself, the state a
//! call sets is the calling thread's.

use std::any::Any;
use std::ffi::{CStr, CString, c_char, c_int};
use std::panic::{self, AssertUnwindSafe};

use libmathcat::errors::Result;
use libmathcat::interface;

pub const STATUS_OK: c_int = 0;
pub const STATUS_ERROR: c_int = 1;
pub const STATUS_PANIC: c_int = 2;

/// The string at `text`, which is empty for a null pointer.
///
/// # Safety
/// `text` is null or points to a NUL-terminated string.
unsafe fn argument(text: *const c_char) -> String {
    if text.is_null() {
        return String::new();
    }
    unsafe { CStr::from_ptr(text) }
        .to_string_lossy()
        .into_owned()
}

fn panic_message(payload: &(dyn Any + Send)) -> String {
    payload
        .downcast_ref::<&str>()
        .map(|message| message.to_string())
        .or_else(|| payload.downcast_ref::<String>().cloned())
        .unwrap_or_else(|| "MathCAT panicked".to_string())
}

/// Runs `call`, sets *status by how it ended and returns its string.
///
/// # Safety
/// `status` is null or points to a writable int.
unsafe fn run(status: *mut c_int, call: impl FnOnce() -> Result<String>) -> *mut c_char {
    let (code, text) = match panic::catch_unwind(AssertUnwindSafe(call)) {
        Ok(Ok(text)) => (STATUS_OK, text),
        Ok(Err(error)) => (STATUS_ERROR, interface::errors_to_string(&error)),
        Err(payload) => (STATUS_PANIC, panic_message(payload.as_ref())),
    };
    if !status.is_null() {
        unsafe { *status = code };
    }
    // A NUL cannot cross as part of a C string; MathCAT has no reason to return one.
    CString::new(text.replace('\0', ""))
        .unwrap_or_default()
        .into_raw()
}

/// Like run, for a call that returns a node's id or MathML with an offset in it, which goes to
/// *offset.
///
/// # Safety
/// `status` and `offset` are each null or point to a writable value of their type.
unsafe fn run_with_offset(
    status: *mut c_int,
    offset: *mut usize,
    call: impl FnOnce() -> Result<(String, usize)>,
) -> *mut c_char {
    unsafe {
        run(status, || {
            let (text, at) = call()?;
            if !offset.is_null() {
                *offset = at;
            }
            Ok(text)
        })
    }
}

/// Frees a string a linda_mathcat function returned.
///
/// # Safety
/// `text` is null or a string a linda_mathcat function returned and was not freed yet.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn linda_mathcat_free(text: *mut c_char) {
    if !text.is_null() {
        drop(unsafe { CString::from_raw(text) });
    }
}

/// MathCAT's version.
///
/// # Safety
/// As for every function here: each pointer is null or valid for what it is documented as.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn linda_mathcat_get_version(status: *mut c_int) -> *mut c_char {
    unsafe { run(status, || Ok(interface::get_version())) }
}

/// Where MathCAT's Rules directory is, which must be set before any call but get_version.
///
/// # Safety
/// See linda_mathcat_get_version.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn linda_mathcat_set_rules_dir(
    dir: *const c_char,
    status: *mut c_int,
) -> *mut c_char {
    let dir = unsafe { argument(dir) };
    unsafe {
        run(status, || {
            interface::set_rules_dir(dir).map(|()| String::new())
        })
    }
}

/// Sets the MathML to speak, braille or navigate, and returns it with an id on each node.
///
/// # Safety
/// See linda_mathcat_get_version.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn linda_mathcat_set_mathml(
    mathml: *const c_char,
    status: *mut c_int,
) -> *mut c_char {
    let mathml = unsafe { argument(mathml) };
    unsafe { run(status, || interface::set_mathml(mathml)) }
}

/// The speech for the MathML set.
///
/// # Safety
/// See linda_mathcat_get_version.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn linda_mathcat_get_spoken_text(status: *mut c_int) -> *mut c_char {
    unsafe { run(status, interface::get_spoken_text) }
}

/// Sets one of MathCAT's preferences.
///
/// # Safety
/// See linda_mathcat_get_version.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn linda_mathcat_set_preference(
    name: *const c_char,
    value: *const c_char,
    status: *mut c_int,
) -> *mut c_char {
    let (name, value) = unsafe { (argument(name), argument(value)) };
    unsafe {
        run(status, || {
            interface::set_preference(name, value).map(|()| String::new())
        })
    }
}

/// The value of one of MathCAT's preferences.
///
/// # Safety
/// See linda_mathcat_get_version.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn linda_mathcat_get_preference(
    name: *const c_char,
    status: *mut c_int,
) -> *mut c_char {
    let name = unsafe { argument(name) };
    unsafe { run(status, || interface::get_preference(name)) }
}

/// The braille for the MathML set, with the node of id `nav_node_id`, when not empty, marked.
///
/// # Safety
/// See linda_mathcat_get_version.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn linda_mathcat_get_braille(
    nav_node_id: *const c_char,
    status: *mut c_int,
) -> *mut c_char {
    let id = unsafe { argument(nav_node_id) };
    unsafe { run(status, || interface::get_braille(id)) }
}

/// The braille for the node navigated to.
///
/// # Safety
/// See linda_mathcat_get_version.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn linda_mathcat_get_navigation_braille(status: *mut c_int) -> *mut c_char {
    unsafe { run(status, interface::get_navigation_braille) }
}

/// Navigates by a key and its modifiers, and returns the speech for where that leads.
///
/// # Safety
/// See linda_mathcat_get_version.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn linda_mathcat_do_navigate_keypress(
    key: usize,
    shift: bool,
    control: bool,
    alt: bool,
    meta: bool,
    status: *mut c_int,
) -> *mut c_char {
    unsafe {
        run(status, || {
            interface::do_navigate_keypress(key, shift, control, alt, meta)
        })
    }
}

/// Navigates by one of MathCAT's commands, and returns the speech for where that leads.
///
/// # Safety
/// See linda_mathcat_get_version.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn linda_mathcat_do_navigate_command(
    command: *const c_char,
    status: *mut c_int,
) -> *mut c_char {
    let command = unsafe { argument(command) };
    unsafe { run(status, || interface::do_navigate_command(command)) }
}

/// The id of the node navigated to, with the offset in it in *offset.
///
/// # Safety
/// See linda_mathcat_get_version.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn linda_mathcat_get_navigation_mathml_id(
    offset: *mut usize,
    status: *mut c_int,
) -> *mut c_char {
    unsafe { run_with_offset(status, offset, interface::get_navigation_mathml_id) }
}

/// The MathML of the node navigated to, with the offset in it in *offset.
///
/// # Safety
/// See linda_mathcat_get_version.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn linda_mathcat_get_navigation_mathml(
    offset: *mut usize,
    status: *mut c_int,
) -> *mut c_char {
    unsafe { run_with_offset(status, offset, interface::get_navigation_mathml) }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Calls `call` with a status to fill and returns the status and the string, freed.
    fn result(call: impl FnOnce(*mut c_int) -> *mut c_char) -> (c_int, String) {
        let mut status = -1;
        let text = call(&mut status);
        assert!(!text.is_null());
        let owned = unsafe { CStr::from_ptr(text) }
            .to_string_lossy()
            .into_owned();
        unsafe { linda_mathcat_free(text) };
        (status, owned)
    }

    #[test]
    fn the_version_is_mathcats() {
        let (status, version) = result(|status| unsafe { linda_mathcat_get_version(status) });
        assert_eq!(status, STATUS_OK);
        assert_eq!(version, "0.7.2");
    }

    #[test]
    fn an_error_is_reported_as_one() {
        let missing = CString::new("/nonexistent/Rules").unwrap();
        let (status, message) =
            result(|status| unsafe { linda_mathcat_set_rules_dir(missing.as_ptr(), status) });
        assert_eq!(status, STATUS_ERROR);
        assert!(!message.is_empty());
    }

    #[test]
    fn a_panic_is_reported_and_not_unwound_into_the_caller() {
        let (status, message) =
            result(|status| unsafe { run(status, || panic!("the rules were wrong")) });
        assert_eq!(status, STATUS_PANIC);
        assert_eq!(message, "the rules were wrong");
    }

    #[test]
    fn the_offset_is_written_and_a_nul_does_not_truncate() {
        let mut offset = 0;
        let (status, text) = result(|status| unsafe {
            run_with_offset(status, &mut offset, || Ok(("a\0b".to_string(), 7)))
        });
        assert_eq!((status, text.as_str(), offset), (STATUS_OK, "ab", 7));
    }
}
