//! Opt-in only on an empty hosted Windows VM. No screenshot, prompt, reply,
//! path, environment value or raw brain output is printed or uploaded.
use super::{engine::*, prefs};
use freefall_client_core::protocol::Mode;
use std::{
    io::{BufRead, BufReader, Read, Write},
    net::TcpListener,
    time::{Duration, Instant},
};

// Minimal loopback LM Studio fixture. Inspect only the presence of an image,
// discard the request, then return a deterministic, read-only Guide response.
fn serve(listener: TcpListener) {
    for _ in 0..2 {
        let (mut stream, peer) = listener.accept().unwrap();
        assert!(peer.ip().is_loopback());
        stream
            .set_read_timeout(Some(Duration::from_secs(10)))
            .unwrap();
        let mut reader = BufReader::new(&stream);
        let mut length = None;
        for line in reader.by_ref().lines() {
            let line = line.unwrap().to_ascii_lowercase();
            if line.is_empty() {
                break;
            }
            assert!(!line.starts_with("authorization:"));
            if let Some(n) = line.strip_prefix("content-length:") {
                length = n.trim().parse::<usize>().ok();
            }
        }
        let mut body = vec![0; length.filter(|&n| n < 8 * 1024 * 1024).unwrap()];
        reader.read_exact(&mut body).unwrap();
        assert!(body.windows(11).any(|w| w == b"data:image/"));
        drop(body);
        let response = concat!(
            "data: {\"choices\":[{\"delta\":{\"content\":\"say \\\"Guide fixture ready\\\"\\n\"}}]}\n\n",
            "data: [DONE]\n\n"
        );
        write!(stream, "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\nContent-Length: {}\r\n\r\n{}", response.len(), response).unwrap();
    }
}

#[test]
#[ignore = "real screen capture on a disposable GitHub-hosted Windows desktop only"]
fn hosted_guide() {
    assert!(std::env::var("RUNNER_ENVIRONMENT").as_deref() == Ok("github-hosted"));
    assert!(std::env::var("JAYFLOW_FRESH_VM").as_deref() == Ok("1"));
    assert!(!crate::runtime::app_dir().unwrap().exists());
    let fixture = "non-secret fixture";
    prefs::save_key(Provider::MeoAi, fixture).unwrap();
    assert!(prefs::load_key(Provider::MeoAi).unwrap() == fixture);
    assert!(prefs::load_key(Provider::DeepSeek).unwrap().is_empty());
    prefs::save_key(Provider::MeoAi, "").unwrap();
    assert!(prefs::load_key(Provider::MeoAi).unwrap().is_empty());
    println!("Fixture DPAPI round trip, separation and removal passed");

    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let settings = Settings {
        provider: Provider::LmStudio,
        base_url: format!("http://{}/v1", listener.local_addr().unwrap()),
        model: "fixture".into(),
        mode: Mode::Guide,
        demo: false,
        ..Settings::default()
    };
    // A missing private target must not start the brain, prompt for
    // desktop access, or echo the titles of other windows.
    let missing = Settings {
        mode: Mode::Background,
        target: "jayflow-missing-fixture".into(),
        ..settings.clone()
    };
    let job = launch(missing, "Read the test window".into()).unwrap();
    loop {
        match job.rx.recv_timeout(Duration::from_secs(10)).unwrap() {
            Event::Status(s) if s == "Đang tìm cửa sổ ứng dụng…" => {}
            Event::Finished(Err(e)) if e.starts_with("Không thể xác minh") && !e.contains('\n') =>
            {
                break;
            }
            _ => panic!("Missing private window must fail before runtime preparation"),
        }
    }
    assert!(crate::runtime::detected().is_none());
    println!("Missing Background target refused before extraction");
    let server = std::thread::spawn(move || serve(listener));
    for phase in ["stop", "remember", "reuse"] {
        let start = Instant::now();
        let job = launch(settings.clone(), "Please describe this fixture.".into()).unwrap();
        let mut asked = false;
        let mut verified = false;
        let mut captured = false;
        let mut replied = false;
        let mut warm = false;
        let mut stop_at = None;
        let mut first_feedback = None;
        loop {
            let remaining = Duration::from_secs(75).saturating_sub(start.elapsed());
            let event = job
                .rx
                .recv_timeout(remaining)
                .expect("Guide timed out or disconnected");
            match event {
                Event::Consent {
                    question,
                    mode,
                    answer,
                } => {
                    assert!(verified && !asked && phase != "reuse" && mode == Mode::Guide);
                    assert!(question.contains("it names no hosted service"));
                    asked = true;
                    if phase == "stop" {
                        stop_at = Some(Instant::now());
                        job.stop();
                        answer.send(ConsentChoice::Deny).ok();
                    } else {
                        answer.send(ConsentChoice::Remember).unwrap();
                    }
                }
                Event::Confirm { .. } => panic!("Unexpected action confirmation in Guide"),
                Event::Status(_) => {
                    first_feedback.get_or_insert(start.elapsed());
                }
                Event::Log(line) => {
                    verified |= line.starts_with("brain verified:");
                    warm |=
                        line.starts_with("timing: brain_ready_ms=") && line.contains("warm=true");
                    if line.starts_with("stage: capturing") {
                        assert!(verified && phase != "stop" && (asked || phase == "reuse"));
                    }
                    captured |= line == "stage: first screen frame captured";
                    replied |= line.starts_with("reply: ") && line.contains("Guide fixture ready");
                    assert!(!line.starts_with("action:"));
                    if line.starts_with("timing: ") && super::safe_stage(&line) {
                        println!("{phase} {line}");
                    }
                }
                Event::Finished(result) => {
                    assert!(verified && asked == (phase != "reuse"));
                    if let Some(at) = stop_at {
                        assert!(matches!(result,Err(e) if e=="Stopped by you."));
                        assert!(!captured && !replied);
                        println!(
                            "Stop at consent to worker finish: {}ms",
                            at.elapsed().as_millis()
                        );
                    } else {
                        assert!(
                            result.is_ok(),
                            "Guide failed; capture={captured} reply={replied}"
                        );
                        assert!(captured && replied && warm);
                    }
                    println!(
                        "Guide {phase} first worker status={}ms total={}ms",
                        first_feedback.unwrap().as_millis(),
                        start.elapsed().as_millis()
                    );
                    break;
                }
            }
        }
    }
    shutdown_warm();
    server.join().unwrap();
}
