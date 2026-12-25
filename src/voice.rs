// Push-to-talk: native WinMM input, explicit recording, in-memory WAV,
// transcription through the chosen Gemini key. No continuous microphone or
// recording written to disk. The user reviews the transcript before sending.
use std::sync::{
    Arc,
    atomic::{AtomicU8, Ordering},
    mpsc::{self, Receiver},
};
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
    if key.trim().is_empty() {
        return Err("Cần Gemini API key để phiên âm giọng nói.".into());
    }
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
#[cfg(not(windows))]
fn transcribe(_: &str, _: Vec<u8>, _: &AtomicU8) -> Result<String, String> {
    Err("Voice unavailable".into())
}
#[cfg(windows)]
fn transcribe(key: &str, wav: Vec<u8>, cancel: &AtomicU8) -> Result<String, String> {
    use std::{
        io::{Read, Write},
        os::windows::process::CommandExt,
        process::{Command, Stdio},
    };
    let python = crate::runtime::ensure()?;
    if cancel.load(Ordering::SeqCst) == 2 {
        return Err("Đã huỷ phiên âm.".into());
    }
    // Fixed official Google endpoint, no arbitrary URLs or redirects. The API
    // key is in the child environment, and raw audio flows via stdin only.
    let script = r#"
import os,sys,json,base64,urllib.request,urllib.error
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): return None
try:
    audio=sys.stdin.buffer.read(4000000)
    body={"contents":[{"parts":[{"text":"Transcribe the user's voice verbatim in its original language. Return only the transcription, no explanation."},{"inline_data":{"mime_type":"audio/wav","data":base64.b64encode(audio).decode()}}]}],"generationConfig":{"temperature":0,"maxOutputTokens":500}}
    req=urllib.request.Request("https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent",data=json.dumps(body).encode(),headers={"x-goog-api-key":os.environ["JAYFLOW_VOICE_KEY"],"Content-Type":"application/json"})
    with urllib.request.build_opener(NoRedirect()).open(req,timeout=25) as r:
        d=json.loads(r.read(1000000))
        text="".join(p.get("text","") for p in d["candidates"][0]["content"]["parts"] if not p.get("thought"))
        print(json.dumps({"text":text},ensure_ascii=True))
except urllib.error.HTTPError as e: print(json.dumps({"error":"Gemini voice HTTP "+str(e.code)}))
except Exception as e: print(json.dumps({"error":"Voice transcription failed: "+type(e).__name__}))
"#;
    let mut child = Command::new(python)
        .args(["-I", "-B", "-c", script])
        .env("JAYFLOW_VOICE_KEY", key)
        .creation_flags(0x08000000)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|e| e.to_string())?;
    if let Some(mut input) = child.stdin.take() {
        if input.write_all(&wav).is_err() {
            let _ = child.kill();
            let _ = child.wait();
            return Err("Không gửi được audio đến bộ phiên âm.".into());
        }
    }
    let mut stdout = child.stdout.take().ok_or("Missing transcription output")?;
    let reader = std::thread::spawn(move || {
        let mut result = Vec::new();
        let _ = stdout.by_ref().take(1_000_000).read_to_end(&mut result);
        result
    });
    let start = Instant::now();
    loop {
        if cancel.load(Ordering::SeqCst) == 2 || start.elapsed() > Duration::from_secs(35) {
            let _ = child.kill();
            let _ = child.wait();
            let _ = reader.join();
            return Err("Đã dừng phiên âm hoặc quá thời gian.".into());
        }
        if child.try_wait().map_err(|e| e.to_string())?.is_some() {
            break;
        }
        std::thread::sleep(Duration::from_millis(45));
    }
    let raw = reader.join().map_err(|_| "Transcription reader failed")?;
    let obj: serde_json::Value =
        serde_json::from_slice(&raw).map_err(|_| "Phản hồi phiên âm không hợp lệ")?;
    if let Some(e) = obj["error"].as_str() {
        return Err(e.into());
    }
    let text = obj["text"].as_str().unwrap_or("").trim();
    if text.is_empty() {
        return Err("Không nhận diện được giọng nói.".into());
    }
    Ok(text.into())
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
}
