// Push-to-talk: native WinMM input, explicit recording, in-memory WAV,
// transcription through the chosen Gemini key. No continuous microphone or
// recording written to disk. The user reviews the transcript before sending.
use std::sync::{
    Arc,
    atomic::{AtomicU8, Ordering},
    mpsc::{self, Receiver},
};
#[cfg(windows)]
use std::time::{Duration, Instant};
#[derive(Debug)]
pub enum VoiceEvent {
    Status(String),
    Transcript(String),
    Error(String),
}
pub struct VoiceJob {
    pub rx: Receiver<VoiceEvent>,
    control: Arc<AtomicU8>,
}
impl VoiceJob {
    pub fn finish(&self) {
        let _ = self
            .control
            .compare_exchange(0, 1, Ordering::SeqCst, Ordering::SeqCst);
    }
    pub fn cancel(&self) {
        self.control.store(2, Ordering::SeqCst)
    }
}
impl Drop for VoiceJob {
    fn drop(&mut self) {
        self.cancel()
    }
}
pub fn start(key: String) -> Result<VoiceJob, String> {
    let key = validate_voice_key(&key)?;
    if !cfg!(windows) {
        return Err("Microphone recording requires Windows.".into());
    }
    let (tx, rx) = mpsc::channel();
    let control = Arc::new(AtomicU8::new(0));
    let c = control.clone();
    std::thread::Builder::new()
        .name("jayflow-voice".into())
        .spawn(move || {
            let result = record(&c).and_then(|wav| {
                if c.load(Ordering::SeqCst) == 2 {
                    return Err("Đã huỷ ghi âm.".into());
                }
                let _ = tx.send(VoiceEvent::Status("Đang nhận dạng giọng nói…".into()));
                transcribe(&key, wav, &c)
            });
            let _ = tx.send(match result {
                Ok(text) => VoiceEvent::Transcript(text),
                Err(e) => VoiceEvent::Error(e),
            });
        })
        .map_err(|e| e.to_string())?;
    Ok(VoiceJob { rx, control })
}
#[cfg(not(windows))]
fn record(_: &AtomicU8) -> Result<Vec<u8>, String> {
    Err("Windows microphone unavailable".into())
}
#[cfg(windows)]
fn record(control: &AtomicU8) -> Result<Vec<u8>, String> {
    use std::mem::size_of;
    use windows_sys::Win32::Media::Audio::*;
    // 16 kHz first, then 48 kHz for devices with no low-rate mapping.
    let mut handle: HWAVEIN = std::ptr::null_mut();
    let mut rate = 16000u32;
    for r in [16000u32, 48000] {
        let format = WAVEFORMATEX {
            wFormatTag: WAVE_FORMAT_PCM as u16,
            nChannels: 1,
            nSamplesPerSec: r,
            nAvgBytesPerSec: r * 2,
            nBlockAlign: 2,
            wBitsPerSample: 16,
            cbSize: 0,
        };
        let rc = unsafe { waveInOpen(&mut handle, WAVE_MAPPER, &format, 0, 0, CALLBACK_NULL) };
        if rc == 0 {
            rate = r;
            break;
        }
        handle = std::ptr::null_mut();
    }
    if handle.is_null() {
        return Err(
            "Không mở được microphone. Kiểm tra quyền microphone trong Windows Settings.".into(),
        );
    }
    let mut samples = vec![0u8; rate as usize * 2 * 20];
    let mut header = Box::<WAVEHDR>::default();
    header.lpData = samples.as_mut_ptr();
    header.dwBufferLength = samples.len() as u32;
    let hsize = size_of::<WAVEHDR>() as u32;
    unsafe {
        if waveInPrepareHeader(handle, &mut *header, hsize) != 0 {
            waveInClose(handle);
            return Err("Không chuẩn bị được microphone.".into());
        }
        let added = waveInAddBuffer(handle, &mut *header, hsize) == 0;
        let started = added && waveInStart(handle) == 0;
        if started {
            let start = Instant::now();
            while control.load(Ordering::SeqCst) == 0 && start.elapsed() < Duration::from_secs(20) {
                std::thread::sleep(Duration::from_millis(25))
            }
        }
        // Reset returns queued buffers before reading the completed header.
        let reset = waveInReset(handle);
        let n = (header.dwBytesRecorded as usize).min(samples.len()) & !1;
        let unprepared = waveInUnprepareHeader(handle, &mut *header, hsize);
        if reset != 0 || unprepared != 0 {
            // A driver may still own these buffers: do not free them or close
            // the handle underneath it. Bounded to a single 20-second buffer.
            std::mem::forget(header);
            std::mem::forget(samples);
            return Err("Microphone driver không trả bộ đệm; hãy khởi động lại app.".into());
        }
        waveInClose(handle);
        if !started {
            return Err("Không bắt đầu được ghi âm.".into());
        }
        if control.load(Ordering::SeqCst) == 2 {
            return Err("Đã huỷ ghi âm.".into());
        }
        if !long_enough(rate, n) {
            return Err("Ghi âm quá ngắn.".into());
        }
        Ok(wav(rate, &samples[..n]))
    }
}
#[cfg(any(windows, test))]
fn long_enough(rate: u32, bytes: usize) -> bool {
    // 16-bit mono PCM: two bytes/sample; minimum 250 ms.
    (bytes as u64) * 4 >= u64::from(rate) * 2
}
#[cfg(any(windows, test))]
fn wav(rate: u32, pcm: &[u8]) -> Vec<u8> {
    let mut b = Vec::with_capacity(44 + pcm.len());
    b.extend(b"RIFF");
    b.extend((36 + pcm.len() as u32).to_le_bytes());
    b.extend(b"WAVEfmt ");
    b.extend(16u32.to_le_bytes());
    b.extend(1u16.to_le_bytes());
    b.extend(1u16.to_le_bytes());
    b.extend(rate.to_le_bytes());
    b.extend((rate * 2).to_le_bytes());
    b.extend(2u16.to_le_bytes());
    b.extend(16u16.to_le_bytes());
    b.extend(b"data");
    b.extend((pcm.len() as u32).to_le_bytes());
    b.extend(pcm);
    b
}
#[cfg(any(windows, test))]
const MAX_AUDIO_BYTES: usize = 4_000_000;
#[cfg(any(windows, test))]
const MAX_RESPONSE_BYTES: usize = 1_000_000;
#[cfg(windows)]
const GEMINI_VOICE_HOST: &str = "generativelanguage.googleapis.com";
#[cfg(windows)]
const GEMINI_VOICE_PATH: &str = "/v1beta/models/gemini-3.5-flash-lite:generateContent";

fn validate_voice_key(raw: &str) -> Result<String, String> {
    if raw.chars().any(char::is_control) {
        return Err("Gemini API key chứa ký tự điều khiển không hợp lệ.".into());
    }
    let key = raw.trim();
    if key.is_empty() {
        return Err("Cần Gemini API key để phiên âm giọng nói.".into());
    }
    if key.len() > 1024 || key.chars().any(char::is_whitespace) {
        return Err("Gemini API key không hợp lệ.".into());
    }
    Ok(key.to_owned())
}

#[cfg(any(windows, test))]
fn base64_encode(input: &[u8]) -> String {
    const TABLE: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::with_capacity(input.len().div_ceil(3) * 4);
    for chunk in input.chunks(3) {
        let b0 = chunk[0];
        let b1 = *chunk.get(1).unwrap_or(&0);
        let b2 = *chunk.get(2).unwrap_or(&0);
        out.push(TABLE[(b0 >> 2) as usize] as char);
        out.push(TABLE[(((b0 & 0x03) << 4) | (b1 >> 4)) as usize] as char);
        if chunk.len() > 1 {
            out.push(TABLE[(((b1 & 0x0f) << 2) | (b2 >> 6)) as usize] as char);
        } else {
            out.push('=');
        }
        if chunk.len() > 2 {
            out.push(TABLE[(b2 & 0x3f) as usize] as char);
        } else {
            out.push('=');
        }
    }
    out
}

#[cfg(any(windows, test))]
fn build_gemini_request_body(wav: &[u8]) -> Result<Vec<u8>, String> {
    if wav.len() > MAX_AUDIO_BYTES {
        return Err("Bản ghi âm vượt quá giới hạn kích thước.".into());
    }
    let payload = serde_json::json!({
        "contents": [{
            "parts": [
                {
                    "text": "Transcribe the user's voice verbatim in its original language. Return only the transcription, no explanation."
                },
                {
                    "inline_data": {
                        "mime_type": "audio/wav",
                        "data": base64_encode(wav)
                    }
                }
            ]
        }],
        "generationConfig": {
            "temperature": 0,
            "maxOutputTokens": 500
        }
    });
    serde_json::to_vec(&payload).map_err(|_| "Không tạo được yêu cầu phiên âm.".into())
}

#[cfg(any(windows, test))]
fn parse_gemini_transcript(raw: &[u8]) -> Result<String, String> {
    if raw.len() > MAX_RESPONSE_BYTES {
        return Err("Phản hồi phiên âm quá lớn.".into());
    }
    let obj: serde_json::Value =
        serde_json::from_slice(raw).map_err(|_| "Phản hồi phiên âm không hợp lệ.".to_owned())?;
    let parts = obj
        .get("candidates")
        .and_then(|c| c.get(0))
        .and_then(|c| c.get("content"))
        .and_then(|c| c.get("parts"))
        .and_then(|p| p.as_array())
        .ok_or_else(|| "Phản hồi phiên âm không hợp lệ.".to_owned())?;
    let mut text = String::new();
    for part in parts {
        if part.get("thought").and_then(|t| t.as_bool()) == Some(true) {
            continue;
        }
        if let Some(chunk) = part.get("text").and_then(|t| t.as_str()) {
            text.push_str(chunk);
        }
    }
    let trimmed = text.trim();
    if trimmed.is_empty() {
        return Err("Không nhận diện được giọng nói.".into());
    }
    Ok(trimmed.to_owned())
}

#[cfg(not(windows))]
fn transcribe(_: &str, _: Vec<u8>, _: &AtomicU8) -> Result<String, String> {
    Err("Voice unavailable".into())
}

#[cfg(windows)]
fn wide(text: &str) -> Vec<u16> {
    text.encode_utf16().chain([0]).collect()
}

#[cfg(windows)]
fn winhttp_post_json(
    host: &str,
    port: u16,
    path: &str,
    secure: bool,
    api_key: &str,
    body: &[u8],
    cancel: &AtomicU8,
) -> Result<Vec<u8>, String> {
    use core::ffi::c_void;
    use std::mem::size_of;
    use std::ptr::{null, null_mut};
    use windows_sys::Win32::Networking::WinHttp::{
        WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY, WINHTTP_FLAG_SECURE, WINHTTP_OPTION_REDIRECT_POLICY,
        WINHTTP_OPTION_REDIRECT_POLICY_NEVER, WINHTTP_QUERY_FLAG_NUMBER, WINHTTP_QUERY_STATUS_CODE,
        WinHttpCloseHandle, WinHttpConnect, WinHttpOpen, WinHttpOpenRequest, WinHttpQueryHeaders,
        WinHttpReadData, WinHttpReceiveResponse, WinHttpSendRequest, WinHttpSetOption,
        WinHttpSetTimeouts,
    };

    struct WinHttpHandle(*mut c_void);
    impl Drop for WinHttpHandle {
        fn drop(&mut self) {
            if !self.0.is_null() {
                unsafe {
                    WinHttpCloseHandle(self.0);
                }
            }
        }
    }

    if cancel.load(Ordering::SeqCst) == 2 {
        return Err("Đã huỷ phiên âm.".into());
    }
    let clean_key = validate_voice_key(api_key)?;
    let body_len = u32::try_from(body.len()).map_err(|_| "Bản ghi âm vượt quá giới hạn.")?;
    let agent = wide("JayFlow/0.2");
    let host_w = wide(host);
    let verb_w = wide("POST");
    let path_w = wide(path);
    // Safe against header injection because validate_voice_key rejects control chars and whitespace.
    let headers_w = wide(&format!(
        "Content-Type: application/json\r\nx-goog-api-key: {clean_key}\r\n"
    ));

    unsafe {
        let session = WinHttpOpen(
            agent.as_ptr(),
            WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY,
            null(),
            null(),
            0,
        );
        if session.is_null() {
            return Err("Không khởi tạo được kết nối HTTPS phiên âm.".into());
        }
        let session = WinHttpHandle(session);
        if WinHttpSetTimeouts(session.0, 10_000, 10_000, 15_000, 25_000) == 0 {
            return Err("Không cấu hình được thời gian chờ phiên âm.".into());
        }
        let policy: u32 = WINHTTP_OPTION_REDIRECT_POLICY_NEVER;
        if WinHttpSetOption(
            session.0,
            WINHTTP_OPTION_REDIRECT_POLICY,
            (&policy as *const u32).cast(),
            size_of::<u32>() as u32,
        ) == 0
        {
            return Err("Không khoá được chính sách chuyển hướng phiên âm.".into());
        }
        if cancel.load(Ordering::SeqCst) == 2 {
            return Err("Đã huỷ phiên âm.".into());
        }
        let connect = WinHttpConnect(session.0, host_w.as_ptr(), port, 0);
        if connect.is_null() {
            return Err("Không kết nối được dịch vụ phiên âm Gemini.".into());
        }
        let connect = WinHttpHandle(connect);
        let flags = if secure { WINHTTP_FLAG_SECURE } else { 0 };
        let request = WinHttpOpenRequest(
            connect.0,
            verb_w.as_ptr(),
            path_w.as_ptr(),
            null(),
            null(),
            null(),
            flags,
        );
        if request.is_null() {
            return Err("Không tạo được yêu cầu phiên âm.".into());
        }
        let request = WinHttpHandle(request);
        if WinHttpSetOption(
            request.0,
            WINHTTP_OPTION_REDIRECT_POLICY,
            (&policy as *const u32).cast(),
            size_of::<u32>() as u32,
        ) == 0
        {
            return Err("Không khoá được chính sách chuyển hướng phiên âm.".into());
        }
        if cancel.load(Ordering::SeqCst) == 2 {
            return Err("Đã huỷ phiên âm.".into());
        }
        let sent = WinHttpSendRequest(
            request.0,
            headers_w.as_ptr(),
            headers_w.len().saturating_sub(1) as u32,
            body.as_ptr().cast(),
            body_len,
            body_len,
            0,
        );
        if sent == 0 || WinHttpReceiveResponse(request.0, null_mut()) == 0 {
            return Err("Không nhận được phản hồi từ dịch vụ phiên âm.".into());
        }
        let mut status: u32 = 0;
        let mut status_len = size_of::<u32>() as u32;
        if WinHttpQueryHeaders(
            request.0,
            WINHTTP_QUERY_STATUS_CODE | WINHTTP_QUERY_FLAG_NUMBER,
            null(),
            (&mut status as *mut u32).cast(),
            &mut status_len,
            null_mut(),
        ) == 0
        {
            return Err("Không đọc được mã trạng thái phiên âm.".into());
        }
        if status != 200 {
            return Err(format!("Gemini voice HTTP {status}"));
        }
        let mut out = Vec::new();
        let mut chunk = [0u8; 8192];
        loop {
            if cancel.load(Ordering::SeqCst) == 2 {
                return Err("Đã huỷ phiên âm.".into());
            }
            let mut read: u32 = 0;
            if WinHttpReadData(
                request.0,
                chunk.as_mut_ptr().cast(),
                chunk.len() as u32,
                &mut read,
            ) == 0
            {
                return Err("Lỗi đọc phản hồi phiên âm.".into());
            }
            if read == 0 {
                break;
            }
            let next_len = out
                .len()
                .checked_add(read as usize)
                .ok_or_else(|| "Phản hồi phiên âm quá lớn.".to_owned())?;
            if next_len > MAX_RESPONSE_BYTES {
                return Err("Phản hồi phiên âm quá lớn.".into());
            }
            out.extend_from_slice(&chunk[..read as usize]);
        }
        Ok(out)
    }
}

#[cfg(windows)]
fn transcribe(key: &str, wav: Vec<u8>, cancel: &AtomicU8) -> Result<String, String> {
    if cancel.load(Ordering::SeqCst) == 2 {
        return Err("Đã huỷ phiên âm.".into());
    }
    let clean_key = validate_voice_key(key)?;
    let body = build_gemini_request_body(&wav)?;
    let raw = winhttp_post_json(
        GEMINI_VOICE_HOST,
        443,
        GEMINI_VOICE_PATH,
        true,
        &clean_key,
        &body,
        cancel,
    )?;
    parse_gemini_transcript(&raw)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn min_recording_is_250_ms_of_16_bit_mono() {
        assert!(!long_enough(16000, 7998));
        assert!(long_enough(16000, 8000));
    }
    #[test]
    fn wav_has_pcm_header() {
        let v = wav(16000, &[1, 2, 3, 4]);
        assert_eq!(&v[..4], b"RIFF");
        assert_eq!(&v[8..12], b"WAVE");
        assert_eq!(&v[40..44], &4u32.to_le_bytes());
        assert_eq!(v.len(), 48);
    }
    #[test]
    fn base64_encodes_rfc4648_vectors() {
        for (input, expected) in [
            (&b""[..], ""),
            (b"f", "Zg=="),
            (b"fo", "Zm8="),
            (b"foo", "Zm9v"),
            (b"foob", "Zm9vYg=="),
            (b"fooba", "Zm9vYmE="),
            (b"foobar", "Zm9vYmFy"),
        ] {
            assert_eq!(base64_encode(input), expected);
        }
    }
    #[test]
    fn validate_voice_key_trims_and_rejects_header_injection() {
        assert_eq!(
            validate_voice_key("  synthetic-key-123  ").unwrap(),
            "synthetic-key-123"
        );
        for bad in [
            "",
            "   ",
            "bad\r\ninjected: 1",
            "bad\nkey",
            "bad\rkey",
            "bad\0key",
            "two parts",
        ] {
            assert!(
                validate_voice_key(bad).is_err(),
                "expected error for {bad:?}"
            );
        }
        assert!(validate_voice_key(&"k".repeat(1025)).is_err());
    }
    #[test]
    fn build_and_parse_gemini_payload_skips_thoughts_and_rejects_oversized() {
        let body = build_gemini_request_body(b"RIFFtest").unwrap();
        let parsed: serde_json::Value = serde_json::from_slice(&body).unwrap();
        assert_eq!(
            parsed["contents"][0]["parts"][1]["inline_data"]["mime_type"],
            "audio/wav"
        );
        assert_eq!(
            parsed["contents"][0]["parts"][1]["inline_data"]["data"],
            base64_encode(b"RIFFtest")
        );
        assert_eq!(parsed["generationConfig"]["temperature"], 0);
        assert_eq!(parsed["generationConfig"]["maxOutputTokens"], 500);
        assert!(build_gemini_request_body(&vec![0u8; MAX_AUDIO_BYTES + 1]).is_err());

        let good = br#"{"candidates":[{"content":{"parts":[{"text":"ignore thought","thought":true},{"text":" Xin ch"},{"text":"ao "}]}}]}"#;
        assert_eq!(parse_gemini_transcript(good).unwrap(), "Xin chao");

        let only_thought =
            br#"{"candidates":[{"content":{"parts":[{"text":"hidden","thought":true}]}}]}"#;
        assert!(parse_gemini_transcript(only_thought).is_err());
        assert!(parse_gemini_transcript(br#"{"candidates":[]}"#).is_err());
        assert!(parse_gemini_transcript(&vec![b' '; MAX_RESPONSE_BYTES + 1]).is_err());
    }

    #[cfg(windows)]
    #[test]
    fn windows_winhttp_posts_headers_refuses_redirects_and_caps_response() {
        use std::io::{Read, Write};
        use std::net::TcpListener;

        fn read_http_request(stream: &mut std::net::TcpStream) -> (String, Vec<u8>) {
            let mut buf = Vec::new();
            let mut temp = [0u8; 4096];
            let header_end = loop {
                let n = stream.read(&mut temp).unwrap();
                assert!(n > 0, "unexpected EOF reading request headers");
                buf.extend_from_slice(&temp[..n]);
                if let Some(pos) = buf.windows(4).position(|w| w == b"\r\n\r\n") {
                    break pos + 4;
                }
            };
            let headers = String::from_utf8(buf[..header_end].to_vec()).unwrap();
            let content_len: usize = headers
                .lines()
                .find_map(|line| {
                    let (k, v) = line.split_once(':')?;
                    k.trim()
                        .eq_ignore_ascii_case("content-length")
                        .then(|| v.trim().parse().ok())?
                })
                .unwrap_or(0);
            let mut body = buf[header_end..].to_vec();
            while body.len() < content_len {
                let n = stream.read(&mut temp).unwrap();
                assert!(n > 0, "unexpected EOF reading request body");
                body.extend_from_slice(&temp[..n]);
            }
            body.truncate(content_len);
            (headers, body)
        }

        // Case 1: 200 OK verifies method, path, headers, body, and transcript parsing.
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        let req_body = b"{\"hello\":\"world\"}".to_vec();
        let expected_body = req_body.clone();
        let srv = std::thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            let (headers, body) = read_http_request(&mut stream);
            let lower = headers.to_ascii_lowercase();
            assert!(headers.starts_with("POST /test HTTP/1.1\r\n"));
            assert!(lower.contains("content-type: application/json\r\n"));
            assert!(lower.contains("x-goog-api-key: synthetic-key\r\n"));
            assert_eq!(body, expected_body);
            let resp_body = br#"{"candidates":[{"content":{"parts":[{"text":"Xin chao"}]}}]}"#;
            let resp = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                resp_body.len()
            );
            stream.write_all(resp.as_bytes()).unwrap();
            stream.write_all(resp_body).unwrap();
        });
        let raw = winhttp_post_json(
            "127.0.0.1",
            port,
            "/test",
            false,
            " synthetic-key ",
            &req_body,
            &AtomicU8::new(0),
        )
        .unwrap();
        srv.join().unwrap();
        assert_eq!(parse_gemini_transcript(&raw).unwrap(), "Xin chao");

        // Case 2: 302 Found must NOT be followed.
        let trap = TcpListener::bind("127.0.0.1:0").unwrap();
        let trap_port = trap.local_addr().unwrap().port();
        trap.set_nonblocking(true).unwrap();
        let redir = TcpListener::bind("127.0.0.1:0").unwrap();
        let redir_port = redir.local_addr().unwrap().port();
        let srv2 = std::thread::spawn(move || {
            let (mut stream, _) = redir.accept().unwrap();
            let _ = read_http_request(&mut stream);
            let resp = format!(
                "HTTP/1.1 302 Found\r\nLocation: http://127.0.0.1:{trap_port}/trap\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
            );
            stream.write_all(resp.as_bytes()).unwrap();
        });
        let err = winhttp_post_json(
            "127.0.0.1",
            redir_port,
            "/redir",
            false,
            "synthetic-key",
            b"{}",
            &AtomicU8::new(0),
        )
        .unwrap_err();
        srv2.join().unwrap();
        assert_eq!(err, "Gemini voice HTTP 302");
        assert!(trap.accept().is_err(), "redirect target must never be hit");

        // Case 3: pre-cancelled request returns immediately without connecting.
        let cancel_err = winhttp_post_json(
            "127.0.0.1",
            trap_port,
            "/never",
            false,
            "synthetic-key",
            b"{}",
            &AtomicU8::new(2),
        )
        .unwrap_err();
        assert!(cancel_err.contains("huỷ"));
        assert!(trap.accept().is_err(), "cancelled request must not connect");

        // Case 4: oversized response is rejected cleanly.
        let big = TcpListener::bind("127.0.0.1:0").unwrap();
        let big_port = big.local_addr().unwrap().port();
        let srv3 = std::thread::spawn(move || {
            let (mut stream, _) = big.accept().unwrap();
            let _ = read_http_request(&mut stream);
            let total = MAX_RESPONSE_BYTES + 1024;
            let resp = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {total}\r\nConnection: close\r\n\r\n"
            );
            let _ = stream.write_all(resp.as_bytes());
            let chunk = [b'x'; 8192];
            let mut sent = 0;
            while sent < total {
                let n = (total - sent).min(chunk.len());
                if stream.write_all(&chunk[..n]).is_err() {
                    break;
                }
                sent += n;
            }
        });
        let big_err = winhttp_post_json(
            "127.0.0.1",
            big_port,
            "/big",
            false,
            "synthetic-key",
            b"{}",
            &AtomicU8::new(0),
        )
        .unwrap_err();
        srv3.join().unwrap();
        assert!(big_err.contains("quá lớn"));
    }
}
