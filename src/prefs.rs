// Preferences are local; credentials are encrypted using Windows DPAPI.
// The personal test build optionally includes a bootstrap credential, never
// in source or the public project. A changed/deleted saved key overrides it.
use crate::engine::{Provider, Settings};
use crate::runtime;
use serde::{Deserialize, Serialize};
use std::path::PathBuf;
#[derive(Serialize, Deserialize)]
struct Preferences {
    provider: Provider,
    model: String,
    fast_model: String,
    base_url: String,
    top: bool,
}
fn dir() -> Result<PathBuf, String> {
    let d = runtime::app_dir()?.join("settings");
    std::fs::create_dir_all(&d).map_err(|e| e.to_string())?;
    Ok(d)
}
fn keyfile(p: Provider) -> Result<PathBuf, String> {
    Ok(dir()?.join(format!("{}.dpapi", p.vendor())))
}
fn marker(p: Provider) -> Result<PathBuf, String> {
    Ok(dir()?.join(format!("{}.configured", p.vendor())))
}

pub fn load() -> (Settings, bool) {
    let mut s = Settings::default();
    let mut top = true;
    if let Ok(d) = dir() {
        if let Ok(raw) = std::fs::read(d.join("preferences.json")) {
            if let Ok(p) = serde_json::from_slice::<Preferences>(&raw) {
                s.provider = p.provider;
                s.model = p.model;
                s.fast_model = p.fast_model;
                s.base_url = p.base_url;
                top = p.top
            }
        }
    }
    s.key = load_key(s.provider).unwrap_or_default();
    (s, top)
}
pub fn save(s: &Settings, top: bool) -> Result<(), String> {
    let p = Preferences {
        provider: s.provider,
        model: s.model.clone(),
        fast_model: s.fast_model.clone(),
        base_url: s.base_url.clone(),
        top,
    };
    let raw = serde_json::to_vec_pretty(&p).map_err(|e| e.to_string())?;
    std::fs::write(dir()?.join("preferences.json"), raw).map_err(|e| e.to_string())?;
    save_key(s.provider, &s.key)
}
pub fn load_key(provider: Provider) -> Result<String, String> {
    let path = keyfile(provider)?;
    if path.is_file() {
        return decrypt(&std::fs::read(path).map_err(|e| e.to_string())?);
    }
    // A deliberately cleared key must not come back from the test bootstrap.
    if marker(provider)?.exists() {
        return Ok(String::new());
    }
    if provider == Provider::Gemini {
        #[cfg(windows)]
        if let Some(seed) = option_env!("JAYFLOW_PERSONAL_GEMINI_KEY") {
            if !seed.is_empty() {
                let _ = save_key(provider, seed);
                return Ok(seed.into());
            }
        }
    }
    Ok(String::new())
}
pub fn save_key(provider: Provider, key: &str) -> Result<(), String> {
    let path = keyfile(provider)?;
    if key.is_empty() {
        if path.exists() {
            std::fs::remove_file(path).map_err(|e| e.to_string())?
        }
    } else {
        let ciphertext = encrypt(key)?;
        std::fs::write(path, ciphertext).map_err(|e| e.to_string())?;
    }
    std::fs::write(marker(provider)?, b"configured").map_err(|e| e.to_string())
}
#[cfg(not(windows))]
fn encrypt(_: &str) -> Result<Vec<u8>, String> {
    Err("Credential storage is Windows only".into())
}
#[cfg(not(windows))]
fn decrypt(_: &[u8]) -> Result<String, String> {
    Err("Credential storage is Windows only".into())
}
#[cfg(windows)]
fn encrypt(key: &str) -> Result<Vec<u8>, String> {
    use windows_sys::Win32::{
        Foundation::LocalFree,
        Security::Cryptography::{CRYPT_INTEGER_BLOB, CRYPTPROTECT_UI_FORBIDDEN, CryptProtectData},
    };
    let input = CRYPT_INTEGER_BLOB {
        cbData: key.len() as u32,
        pbData: key.as_ptr() as *mut u8,
    };
    let mut out = CRYPT_INTEGER_BLOB {
        cbData: 0,
        pbData: std::ptr::null_mut(),
    };
    unsafe {
        if CryptProtectData(
            &input,
            std::ptr::null(),
            std::ptr::null(),
            std::ptr::null(),
            std::ptr::null(),
            CRYPTPROTECT_UI_FORBIDDEN,
            &mut out,
        ) == 0
        {
            return Err("Windows could not encrypt API key".into());
        }
        let result = std::slice::from_raw_parts(out.pbData, out.cbData as usize).to_vec();
        LocalFree(out.pbData.cast());
        Ok(result)
    }
}
#[cfg(windows)]
fn decrypt(bytes: &[u8]) -> Result<String, String> {
    use windows_sys::Win32::{
        Foundation::LocalFree,
        Security::Cryptography::{
            CRYPT_INTEGER_BLOB, CRYPTPROTECT_UI_FORBIDDEN, CryptUnprotectData,
        },
    };
    let input = CRYPT_INTEGER_BLOB {
        cbData: bytes.len() as u32,
        pbData: bytes.as_ptr() as *mut u8,
    };
    let mut out = CRYPT_INTEGER_BLOB {
        cbData: 0,
        pbData: std::ptr::null_mut(),
    };
    unsafe {
        if CryptUnprotectData(
            &input,
            std::ptr::null_mut(),
            std::ptr::null(),
            std::ptr::null(),
            std::ptr::null(),
            CRYPTPROTECT_UI_FORBIDDEN,
            &mut out,
        ) == 0
        {
            return Err("Windows could not decrypt API key".into());
        }
        let result =
            String::from_utf8(std::slice::from_raw_parts(out.pbData, out.cbData as usize).to_vec())
                .map_err(|_| "Invalid credential".into());
        std::ptr::write_bytes(out.pbData, 0, out.cbData as usize);
        LocalFree(out.pbData.cast());
        result
    }
}
