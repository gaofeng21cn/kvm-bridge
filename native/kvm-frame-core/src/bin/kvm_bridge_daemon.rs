use kvm_frame_core::KvmFrameBuffer;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::{BTreeSet, VecDeque};
use std::env;
use std::fs::{self, File, OpenOptions};
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{Shutdown, TcpListener, TcpStream, ToSocketAddrs};
use std::os::unix::fs::{OpenOptionsExt, PermissionsExt};
use std::os::unix::io::AsRawFd;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

static STOP_REQUESTED: AtomicBool = AtomicBool::new(false);

extern "C" fn handle_shutdown_signal(_sig: libc::c_int) {
    STOP_REQUESTED.store(true, Ordering::SeqCst);
}

#[derive(Clone, Debug, Deserialize)]
struct DeviceProfile {
    #[serde(default = "default_backend")]
    backend: String,
    #[serde(default)]
    device_id: Option<String>,
    #[serde(default)]
    device_name: Option<String>,
    #[serde(default)]
    transport: Option<String>,
    #[serde(default)]
    vision_policy: Option<String>,
    #[serde(default)]
    resolution: Option<[u32; 2]>,
    #[serde(default)]
    host: Option<String>,
    #[serde(default)]
    port: Option<u16>,
    #[serde(default)]
    base_url: Option<String>,
    #[serde(default)]
    auth_token_env: Option<String>,
    #[serde(default)]
    username_env: Option<String>,
    #[serde(default)]
    password_env: Option<String>,
    #[serde(default = "default_true")]
    incremental: bool,
    #[serde(default = "default_jpeg_quality")]
    jpeg_quality: u8,
}

fn default_backend() -> String {
    "mock".to_string()
}

fn default_true() -> bool {
    true
}

fn default_jpeg_quality() -> u8 {
    82
}

#[derive(Clone, Serialize)]
struct RecorderEvent {
    seq: u64,
    kind: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    x: Option<i32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    y: Option<i32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    button: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    dy: Option<i32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    key_code: Option<String>,
    timestamp_ms: u64,
}

struct TeachingRecorder {
    enabled: bool,
    next_seq: u64,
    events: VecDeque<RecorderEvent>,
}

impl TeachingRecorder {
    fn new() -> Self {
        Self {
            enabled: false,
            next_seq: 1,
            events: VecDeque::with_capacity(256),
        }
    }

    fn status_json(&self) -> Value {
        json!({
            "recording_enabled": self.enabled,
            "event_count": self.events.len(),
            "latest_seq": self.events.back().map(|e| e.seq).unwrap_or(0),
        })
    }

    fn push(&mut self, mut ev: RecorderEvent) {
        if !self.enabled {
            return;
        }
        ev.seq = self.next_seq;
        self.next_seq += 1;
        if self.events.len() >= 512 {
            self.events.pop_front();
        }
        self.events.push_back(ev);
    }

    fn set_enabled(&mut self, enabled: bool) -> Value {
        self.enabled = enabled;
        self.status_json()
    }

    fn clear(&mut self) -> Value {
        self.events.clear();
        self.status_json()
    }

    fn list_since(&self, since_seq: u64) -> Vec<RecorderEvent> {
        self.events
            .iter()
            .filter(|e| e.seq > since_seq)
            .cloned()
            .collect()
    }
}

struct MockDesktop {
    fb: KvmFrameBuffer,
    connected: bool,
    pointer_x: i32,
    pointer_y: i32,
    button_down: bool,
    active_tab: usize,
    saved_draft: bool,
    dirty_overlay: bool,
}

impl MockDesktop {
    fn new(width: u32, height: u32) -> Self {
        let w = width.clamp(320, 3840);
        let h = height.clamp(240, 2160);
        Self {
            fb: KvmFrameBuffer::new(w, h),
            connected: false,
            pointer_x: (w / 2) as i32,
            pointer_y: (h / 2) as i32,
            button_down: false,
            active_tab: 0,
            saved_draft: false,
            dirty_overlay: true,
        }
    }

    fn render_jpeg(&mut self, quality: u8) -> Result<(Vec<u8>, (u32, u32)), String> {
        let w = self.fb.width();
        let h = self.fb.height();
        if self.dirty_overlay {
            let _ = self.fb.fill_solid_rgb(0, 0, w, h, 243, 246, 251);
            let _ = self.fb.fill_solid_rgb(0, 0, w, 52.min(h), 24, 34, 52);
            let tabs: [(u32, u32, [u8; 3]); 4] = [
                (28, 96, [59, 130, 246]),
                (140, 96, [16, 185, 129]),
                (252, 112, [139, 92, 246]),
                (384, 104, [245, 158, 11]),
            ];
            for (idx, (tx, tw, accent)) in tabs.iter().enumerate() {
                if *tx + *tw < w && h > 104 {
                    let (r, g, b) = if self.active_tab == idx {
                        (accent[0], accent[1], accent[2])
                    } else {
                        (212, 220, 233)
                    };
                    let _ = self.fb.fill_solid_rgb(*tx, 66, *tw, 30, r, g, b);
                }
            }
            if h > 220 && w > 120 {
                let card_w = (w - 56).min(760);
                let card_h = (h - 150).min(460);
                let _ = self.fb.fill_solid_rgb(28, 116, card_w, card_h, 255, 255, 255);
                let stripe = match self.active_tab {
                    0 => [59, 130, 246],
                    1 => [16, 185, 129],
                    _ => [139, 92, 246],
                };
                let _ = self
                    .fb
                    .fill_solid_rgb(28, 116, card_w, 6, stripe[0], stripe[1], stripe[2]);
                if self.saved_draft && w > 640 {
                    let _ = self.fb.fill_solid_rgb(512, 66, 108, 30, 22, 163, 74);
                }
            }
            let cx = (self.pointer_x.max(4) as u32).min(w.saturating_sub(5));
            let cy = (self.pointer_y.max(4) as u32).min(h.saturating_sub(5));
            let (cr, cg, cb) = if self.button_down {
                (239, 68, 68)
            } else {
                (15, 23, 42)
            };
            let _ = self
                .fb
                .fill_solid_rgb(cx.saturating_sub(4), cy.saturating_sub(1), 9, 3, cr, cg, cb);
            let _ = self
                .fb
                .fill_solid_rgb(cx.saturating_sub(1), cy.saturating_sub(4), 3, 9, cr, cg, cb);
            self.dirty_overlay = false;
        }
        let bytes = self
            .fb
            .encode_jpeg(quality)
            .map_err(|e| e.to_string())?
            .to_vec();
        Ok((bytes, (w, h)))
    }
}

struct VncRfbSession {
    host: String,
    port: u16,
    incremental: bool,
    quality: u8,
    stream: Option<TcpStream>,
    fb: KvmFrameBuffer,
    has_initial_frame: bool,
    pointer_x: u16,
    pointer_y: u16,
    button_mask: u8,
}

impl VncRfbSession {
    fn new(cfg: &DeviceProfile) -> Self {
        let host = cfg.host.clone().unwrap_or_else(|| "127.0.0.1".to_string());
        let port = cfg.port.unwrap_or(5900);
        let [w, h] = cfg.resolution.unwrap_or([1280, 720]);
        Self {
            host,
            port,
            incremental: cfg.incremental,
            quality: cfg.jpeg_quality,
            stream: None,
            fb: KvmFrameBuffer::new(w, h),
            has_initial_frame: false,
            pointer_x: 0,
            pointer_y: 0,
            button_mask: 0,
        }
    }

    fn connect(&mut self) -> Result<(), String> {
        if self.stream.is_some() {
            return Ok(());
        }
        let addr_str = format!("{}:{}", self.host, self.port);
        let addr = addr_str
            .to_socket_addrs()
            .map_err(|e| format!("VNC DNS resolution failed: {e}"))?
            .next()
            .ok_or_else(|| "VNC address resolved to empty set".to_string())?;
        let mut s = TcpStream::connect_timeout(&addr, Duration::from_secs(8))
            .map_err(|e| format!("VNC connect failed: {e}"))?;
        let _ = s.set_read_timeout(Some(Duration::from_secs(12)));
        let _ = s.set_write_timeout(Some(Duration::from_secs(8)));
        let _ = s.set_nodelay(true);

        let mut ver = [0u8; 12];
        s.read_exact(&mut ver)
            .map_err(|e| format!("VNC version read failed: {e}"))?;
        if !ver.starts_with(b"RFB ") {
            return Err("Invalid RFB server banner.".to_string());
        }
        s.write_all(b"RFB 003.008\n")
            .map_err(|e| format!("VNC version write failed: {e}"))?;

        let mut nsec = [0u8; 1];
        s.read_exact(&mut nsec).map_err(|e| e.to_string())?;
        if nsec[0] == 0 {
            return Err("VNC server rejected connection.".to_string());
        }
        let mut sec_types = vec![0u8; nsec[0] as usize];
        s.read_exact(&mut sec_types).map_err(|e| e.to_string())?;
        if !sec_types.contains(&1) {
            return Err("VNC server requires authentication not enabled in profile.".to_string());
        }
        s.write_all(&[1u8]).map_err(|e| e.to_string())?;
        let mut sec_res = [0u8; 4];
        s.read_exact(&mut sec_res).map_err(|e| e.to_string())?;
        if u32::from_be_bytes(sec_res) != 0 {
            return Err("VNC security handshake failed.".to_string());
        }

        s.write_all(&[1u8]).map_err(|e| e.to_string())?; // shared = 1
        let mut server_init = [0u8; 24];
        s.read_exact(&mut server_init).map_err(|e| e.to_string())?;
        let w = u16::from_be_bytes([server_init[0], server_init[1]]) as u32;
        let h = u16::from_be_bytes([server_init[2], server_init[3]]) as u32;
        let name_len = u32::from_be_bytes([
            server_init[20],
            server_init[21],
            server_init[22],
            server_init[23],
        ]) as usize;
        if name_len > 65536 {
            return Err("VNC server desktop name too long.".to_string());
        }
        if name_len > 0 {
            let mut name_buf = vec![0u8; name_len];
            s.read_exact(&mut name_buf).map_err(|e| e.to_string())?;
        }
        self.fb.resize(w.max(1), h.max(1));
        self.has_initial_frame = false;

        // SetPixelFormat: 32bpp, depth 24, big_endian=0, true_color=1, max 255/255/255, shifts 16/8/0
        let set_pix: [u8; 20] = [
            0, 0, 0, 0, 32, 24, 0, 1, 0, 255, 0, 255, 0, 255, 16, 8, 0, 0, 0, 0,
        ];
        s.write_all(&set_pix).map_err(|e| e.to_string())?;

        // SetEncodings: CopyRect (1), RRE (2), Raw (0), DesktopSize (-223)
        let mut set_enc = Vec::with_capacity(20);
        set_enc.extend_from_slice(&[2, 0, 0, 4]);
        for enc in [1i32, 2i32, 0i32, -223i32] {
            set_enc.extend_from_slice(&enc.to_be_bytes());
        }
        s.write_all(&set_enc).map_err(|e| e.to_string())?;
        s.flush().map_err(|e| e.to_string())?;
        self.stream = Some(s);
        Ok(())
    }

    fn disconnect(&mut self) {
        if let Some(s) = self.stream.take() {
            let _ = s.shutdown(Shutdown::Both);
        }
        self.has_initial_frame = false;
        self.button_mask = 0;
    }

    fn capture_jpeg(&mut self) -> Result<(Vec<u8>, (u32, u32)), String> {
        let Some(s) = self.stream.as_mut() else {
            return Err("VNC session is closed.".to_string());
        };
        let w = self.fb.width().min(u16::MAX as u32) as u16;
        let h = self.fb.height().min(u16::MAX as u32) as u16;
        self.fb.reset_dirty();
        let inc = if self.has_initial_frame && self.incremental {
            1u8
        } else {
            0u8
        };
        let mut req = [0u8; 10];
        req[0] = 3;
        req[1] = inc;
        req[6..8].copy_from_slice(&w.to_be_bytes());
        req[8..10].copy_from_slice(&h.to_be_bytes());
        s.write_all(&req).map_err(|e| e.to_string())?;
        s.flush().map_err(|e| e.to_string())?;

        loop {
            let mut mtype = [0u8; 1];
            s.read_exact(&mut mtype).map_err(|e| e.to_string())?;
            match mtype[0] {
                0 => {
                    let mut hdr = [0u8; 3];
                    s.read_exact(&mut hdr).map_err(|e| e.to_string())?;
                    let n_rects = u16::from_be_bytes([hdr[1], hdr[2]]) as usize;
                    for _ in 0..n_rects {
                        let mut rhdr = [0u8; 12];
                        s.read_exact(&mut rhdr).map_err(|e| e.to_string())?;
                        let rx = u16::from_be_bytes([rhdr[0], rhdr[1]]) as u32;
                        let ry = u16::from_be_bytes([rhdr[2], rhdr[3]]) as u32;
                        let rw = u16::from_be_bytes([rhdr[4], rhdr[5]]) as u32;
                        let rh = u16::from_be_bytes([rhdr[6], rhdr[7]]) as u32;
                        let enc = i32::from_be_bytes([rhdr[8], rhdr[9], rhdr[10], rhdr[11]]);
                        match enc {
                            0 => {
                                let len = (rw as usize)
                                    .checked_mul(rh as usize)
                                    .and_then(|p| p.checked_mul(4))
                                    .ok_or("Raw rect overflow")?;
                                let mut raw = vec![0u8; len];
                                s.read_exact(&mut raw).map_err(|e| e.to_string())?;
                                // RFB little-endian BGRX -> RGBX
                                for px in raw.chunks_exact_mut(4) {
                                    px.swap(0, 2);
                                }
                                self.fb
                                    .apply_raw_rgbx(rx, ry, rw, rh, &raw)
                                    .map_err(|e| e.to_string())?;
                            }
                            1 => {
                                let mut cp = [0u8; 4];
                                s.read_exact(&mut cp).map_err(|e| e.to_string())?;
                                let sx = u16::from_be_bytes([cp[0], cp[1]]) as u32;
                                let sy = u16::from_be_bytes([cp[2], cp[3]]) as u32;
                                self.fb
                                    .apply_copyrect(rx, ry, rw, rh, sx, sy)
                                    .map_err(|e| e.to_string())?;
                            }
                            2 => {
                                let mut rre_hdr = [0u8; 8];
                                s.read_exact(&mut rre_hdr).map_err(|e| e.to_string())?;
                                let n_sub = u32::from_be_bytes([
                                    rre_hdr[0], rre_hdr[1], rre_hdr[2], rre_hdr[3],
                                ]) as usize;
                                if n_sub > 1_000_000 {
                                    return Err("Excessive RRE subrectangle count.".to_string());
                                }
                                let mut payload = Vec::with_capacity(8 + n_sub * 12);
                                let mut bg = [rre_hdr[4], rre_hdr[5], rre_hdr[6], rre_hdr[7]];
                                bg.swap(0, 2);
                                payload.extend_from_slice(&rre_hdr[0..4]);
                                payload.extend_from_slice(&bg);
                                if n_sub > 0 {
                                    let mut subs = vec![0u8; n_sub * 12];
                                    s.read_exact(&mut subs).map_err(|e| e.to_string())?;
                                    for sub in subs.chunks_exact_mut(12) {
                                        sub.swap(0, 2);
                                    }
                                    payload.extend_from_slice(&subs);
                                }
                                self.fb
                                    .apply_rre_rgbx(rx, ry, rw, rh, &payload)
                                    .map_err(|e| e.to_string())?;
                            }
                            -223 => {
                                self.fb.resize(rw.max(1), rh.max(1));
                                self.has_initial_frame = false;
                            }
                            other => return Err(format!("Unsupported VNC encoding {other}")),
                        }
                    }
                    self.has_initial_frame = true;
                    let bytes = self
                        .fb
                        .encode_jpeg(self.quality)
                        .map_err(|e| e.to_string())?
                        .to_vec();
                    return Ok((bytes, (self.fb.width(), self.fb.height())));
                }
                2 => continue, // Bell
                3 => {
                    let mut cut_hdr = [0u8; 7];
                    s.read_exact(&mut cut_hdr).map_err(|e| e.to_string())?;
                    let len =
                        u32::from_be_bytes([cut_hdr[3], cut_hdr[4], cut_hdr[5], cut_hdr[6]])
                            as usize;
                    if len > 1_048_576 {
                        return Err("VNC ServerCutText too large.".to_string());
                    }
                    if len > 0 {
                        let mut discard = vec![0u8; len];
                        s.read_exact(&mut discard).map_err(|e| e.to_string())?;
                    }
                }
                other => return Err(format!("Unsupported VNC server message {other}")),
            }
        }
    }

    fn send_pointer(&mut self) -> Result<(), String> {
        let Some(s) = self.stream.as_mut() else {
            return Err("VNC session is closed.".to_string());
        };
        let mut msg = [0u8; 6];
        msg[0] = 5;
        msg[1] = self.button_mask;
        msg[2..4].copy_from_slice(&self.pointer_x.to_be_bytes());
        msg[4..6].copy_from_slice(&self.pointer_y.to_be_bytes());
        s.write_all(&msg).map_err(|e| e.to_string())?;
        s.flush().map_err(|e| e.to_string())
    }

    fn send_key(&mut self, key_code: &str, down: bool) -> Result<(), String> {
        let Some(s) = self.stream.as_mut() else {
            return Err("VNC session is closed.".to_string());
        };
        let sym = map_keysym(key_code).ok_or_else(|| format!("Unmapped VNC keysym: {key_code}"))?;
        let mut msg = [0u8; 8];
        msg[0] = 4;
        msg[1] = u8::from(down);
        msg[4..8].copy_from_slice(&sym.to_be_bytes());
        s.write_all(&msg).map_err(|e| e.to_string())?;
        s.flush().map_err(|e| e.to_string())
    }
}

fn map_keysym(code: &str) -> Option<u32> {
    if let Some(rest) = code.strip_prefix("Key") {
        if rest.len() == 1 {
            let ch = rest.chars().next()?;
            if ch.is_ascii_alphabetic() {
                return Some(ch.to_ascii_lowercase() as u32);
            }
        }
    }
    if let Some(rest) = code.strip_prefix("Digit") {
        if rest.len() == 1 {
            let ch = rest.chars().next()?;
            if ch.is_ascii_digit() {
                return Some(ch as u32);
            }
        }
    }
    if let Some(rest) = code.strip_prefix('F') {
        if let Ok(idx) = rest.parse::<u32>() {
            if (1..=12).contains(&idx) {
                return Some(0xFFBE + (idx - 1));
            }
        }
    }
    match code {
        "Enter" => Some(0xFF0D),
        "Tab" => Some(0xFF09),
        "Escape" => Some(0xFF1B),
        "Backspace" => Some(0xFF08),
        "Delete" => Some(0xFFFF),
        "Insert" => Some(0xFF63),
        "Home" => Some(0xFF50),
        "End" => Some(0xFF57),
        "PageUp" => Some(0xFF55),
        "PageDown" => Some(0xFF56),
        "ArrowLeft" => Some(0xFF51),
        "ArrowUp" => Some(0xFF52),
        "ArrowRight" => Some(0xFF53),
        "ArrowDown" => Some(0xFF54),
        "ShiftLeft" => Some(0xFFE1),
        "ShiftRight" => Some(0xFFE2),
        "ControlLeft" => Some(0xFFE3),
        "ControlRight" => Some(0xFFE4),
        "AltLeft" => Some(0xFFE9),
        "AltRight" => Some(0xFFEA),
        "MetaLeft" => Some(0xFFEB),
        "MetaRight" => Some(0xFFEC),
        "CapsLock" => Some(0xFFE5),
        "Space" => Some(0x0020),
        _ => None,
    }
}

struct PiKvmSession {
    variant: String,
    base_url: String,
    auth_token_env: Option<String>,
    username_env: Option<String>,
    password_env: Option<String>,
    connected: bool,
    last_size: (u32, u32),
}

impl PiKvmSession {
    fn new(cfg: &DeviceProfile) -> Self {
        let base_url = cfg
            .base_url
            .clone()
            .unwrap_or_else(|| {
                cfg.host
                    .as_ref()
                    .map(|h| format!("https://{h}"))
                    .unwrap_or_default()
            })
            .trim_end_matches('/')
            .to_string();
        let [w, h] = cfg.resolution.unwrap_or([1280, 720]);
        Self {
            variant: cfg.backend.clone(),
            base_url,
            auth_token_env: cfg.auth_token_env.clone(),
            username_env: cfg.username_env.clone(),
            password_env: cfg.password_env.clone(),
            connected: false,
            last_size: (w, h),
        }
    }

    fn request(&self, method: &str, path: &str) -> Result<Vec<u8>, String> {
        if self.base_url.is_empty() {
            return Err(format!("{} base_url is not configured.", self.variant));
        }
        let url = format!("{}{}", self.base_url, path);
        let mut cmd = Command::new("/usr/bin/curl");
        cmd.args([
            "-fsS",
            "--connect-timeout",
            "5",
            "--max-time",
            "15",
            "-X",
            method,
        ]);
        if let Some(env_key) = &self.auth_token_env {
            if let Ok(tok) = env::var(env_key) {
                if !tok.trim().is_empty() {
                    cmd.arg("-H")
                        .arg(format!("Authorization: Bearer {}", tok.trim()));
                }
            }
        }
        if let Some(u_key) = &self.username_env {
            if let Ok(u) = env::var(u_key) {
                if !u.trim().is_empty() {
                    cmd.arg("-H").arg(format!("X-KVMD-User: {}", u.trim()));
                }
            }
        }
        if let Some(p_key) = &self.password_env {
            if let Ok(p) = env::var(p_key) {
                if !p.is_empty() {
                    cmd.arg("-H").arg(format!("X-KVMD-Passwd: {p}"));
                }
            }
        }
        cmd.arg(&url);
        let out = cmd.output().map_err(|e| format!("curl failed: {e}"))?;
        if !out.status.success() {
            return Err(format!(
                "{} request failed for {path}: {}",
                self.variant,
                String::from_utf8_lossy(&out.stderr).trim()
            ));
        }
        Ok(out.stdout)
    }

    fn connect(&mut self) -> Result<(), String> {
        let raw = self.request("GET", "/api/info")?;
        if let Ok(val) = serde_json::from_slice::<Value>(&raw) {
            if val.get("ok") == Some(&Value::Bool(false)) {
                return Err(format!("{} rejected /api/info handshake.", self.variant));
            }
        }
        self.connected = true;
        Ok(())
    }

    fn capture_jpeg(&mut self) -> Result<(Vec<u8>, (u32, u32)), String> {
        let raw = self.request("GET", "/api/streamer/snapshot")?;
        if let Some(dim) = parse_jpeg_dimensions(&raw) {
            self.last_size = dim;
        }
        Ok((raw, self.last_size))
    }

    fn hid_point(&self, x: i32, y: i32) -> (i32, i32) {
        let w = (self.last_size.0.max(2) - 1) as f64;
        let h = (self.last_size.1.max(2) - 1) as f64;
        let hx = ((x.max(0) as f64) / w * 65535.0 - 32768.0).round() as i32;
        let hy = ((y.max(0) as f64) / h * 65535.0 - 32768.0).round() as i32;
        (hx.clamp(-32768, 32767), hy.clamp(-32768, 32767))
    }
}

fn parse_jpeg_dimensions(data: &[u8]) -> Option<(u32, u32)> {
    if data.len() < 4 || data[0] != 0xFF || data[1] != 0xD8 {
        return None;
    }
    let mut i = 2;
    while i + 9 < data.len() {
        if data[i] != 0xFF {
            i += 1;
            continue;
        }
        let marker = data[i + 1];
        if marker == 0xFF {
            i += 1;
            continue;
        }
        if matches!(marker, 0xC0 | 0xC1 | 0xC2) {
            let h = u16::from_be_bytes([data[i + 5], data[i + 6]]) as u32;
            let w = u16::from_be_bytes([data[i + 7], data[i + 8]]) as u32;
            if w > 0 && h > 0 {
                return Some((w, h));
            }
        }
        if matches!(marker, 0xD8 | 0xD9) {
            i += 2;
            continue;
        }
        let seg_len = u16::from_be_bytes([data[i + 2], data[i + 3]]) as usize;
        if seg_len < 2 {
            break;
        }
        i += 2 + seg_len;
    }
    None
}

enum BackendImpl {
    Mock(MockDesktop),
    Vnc(VncRfbSession),
    PiKvm(PiKvmSession),
}

struct CachedFrame {
    captured_at: Instant,
    size: (u32, u32),
    jpeg: Vec<u8>,
}

struct GatewayState {
    profile_path: PathBuf,
    cfg: DeviceProfile,
    backend: BackendImpl,
    control_mode: String,
    agent_epoch: u64,
    agent_owner: Option<String>,
    agent_lease_epoch: u64,
    agent_deadline: Option<Instant>,
    manual_owner: Option<String>,
    manual_seen: Instant,
    manual_sequence: u64,
    held_keys: BTreeSet<String>,
    held_buttons: BTreeSet<String>,
    cached_frame: Option<CachedFrame>,
    recorder: TeachingRecorder,
}

impl GatewayState {
    fn new(profile_path: PathBuf, cfg: DeviceProfile) -> Self {
        let [w, h] = cfg.resolution.unwrap_or([1280, 720]);
        let backend_kind = cfg.backend.to_ascii_lowercase();
        let backend = match backend_kind.as_str() {
            "vnc" | "vnc_rfb" => BackendImpl::Vnc(VncRfbSession::new(&cfg)),
            "pikvm" | "jetkvm" | "nanokvm" | "tinypilot" => {
                BackendImpl::PiKvm(PiKvmSession::new(&cfg))
            }
            _ => BackendImpl::Mock(MockDesktop::new(w, h)),
        };
        let control_path = profile_path.with_extension("control.json");
        let initial_mode = fs::read_to_string(&control_path)
            .ok()
            .and_then(|s| serde_json::from_str::<Value>(&s).ok())
            .and_then(|v| v.get("mode").and_then(|m| m.as_str()).map(String::from))
            .unwrap_or_else(|| "paused".to_string());
        Self {
            profile_path,
            cfg,
            backend,
            control_mode: initial_mode,
            agent_epoch: 1,
            agent_owner: None,
            agent_lease_epoch: 0,
            agent_deadline: None,
            manual_owner: None,
            manual_seen: Instant::now(),
            manual_sequence: 0,
            held_keys: BTreeSet::new(),
            held_buttons: BTreeSet::new(),
            cached_frame: None,
            recorder: TeachingRecorder::new(),
        }
    }

    fn is_connected(&self) -> bool {
        match &self.backend {
            BackendImpl::Mock(m) => m.connected,
            BackendImpl::Vnc(v) => v.stream.is_some(),
            BackendImpl::PiKvm(p) => p.connected,
        }
    }

    fn backend_label(&self) -> &str {
        match &self.backend {
            BackendImpl::Mock(_) => "mock",
            BackendImpl::Vnc(_) => "vnc",
            BackendImpl::PiKvm(p) => p.variant.as_str(),
        }
    }

    fn transport_label(&self) -> &str {
        if let Some(t) = &self.cfg.transport {
            return t.as_str();
        }
        match &self.backend {
            BackendImpl::Mock(_) => "loopback_mock",
            _ => "direct",
        }
    }

    fn device_label(&self) -> String {
        self.cfg.device_name.clone().unwrap_or_else(|| match &self.backend {
            BackendImpl::Mock(_) => "Mock-Workstation".to_string(),
            BackendImpl::Vnc(_) => "VNC-Workstation".to_string(),
            BackendImpl::PiKvm(p) => format!("{}-Device", p.variant.to_ascii_uppercase()),
        })
    }

    fn set_control_mode(&mut self, next: &str) {
        self.control_mode = next.to_string();
        let control_path = self.profile_path.with_extension("control.json");
        let _ = atomic_write_json(&control_path, &json!({ "mode": next }), 0o600);
    }

    fn release_inputs(&mut self) {
        let keys: Vec<String> = self.held_keys.iter().cloned().collect();
        let buttons: Vec<String> = self.held_buttons.iter().cloned().collect();
        match &mut self.backend {
            BackendImpl::Mock(m) => {
                m.button_down = false;
                m.dirty_overlay = true;
            }
            BackendImpl::Vnc(v) => {
                if v.stream.is_some() {
                    for key in &keys {
                        let _ = v.send_key(key, false);
                    }
                    if v.button_mask != 0 {
                        v.button_mask = 0;
                        let _ = v.send_pointer();
                    }
                } else {
                    v.button_mask = 0;
                }
            }
            BackendImpl::PiKvm(p) => {
                if p.connected {
                    for key in &keys {
                        let path = format!("/api/hid/events/send_key?key={key}&state=false");
                        let _ = p.request("POST", &path);
                    }
                    for btn in &buttons {
                        let path = format!(
                            "/api/hid/events/send_mouse_button?button={btn}&state=false"
                        );
                        let _ = p.request("POST", &path);
                    }
                }
            }
        }
        self.held_keys.clear();
        self.held_buttons.clear();
    }

    fn expire_manual_if_stale(&mut self, max_idle: Duration) {
        if self.control_mode == "manual"
            && self.manual_owner.is_some()
            && self.manual_seen.elapsed() > max_idle
        {
            self.agent_epoch += 1;
            self.manual_owner = None;
            self.manual_sequence = 0;
            self.release_inputs();
            self.set_control_mode("paused");
        }
    }

    fn agent_lease_active(&self) -> bool {
        self.control_mode == "agent"
            && self.agent_owner.is_some()
            && self.agent_lease_epoch == self.agent_epoch
            && self
                .agent_deadline
                .map(|d| Instant::now() < d)
                .unwrap_or(false)
    }

    fn status_payload(&self, include_manual_session: bool) -> Value {
        let lease_active = self.agent_lease_active();
        let owner = match self.control_mode.as_str() {
            "manual" => "manual",
            "paused" => "paused",
            "handoff" => "external_handoff",
            "agent" if lease_active => "agent",
            _ => "none",
        };
        let frame_age_ms = if self.is_connected() {
            self.cached_frame
                .as_ref()
                .map(|f| f.captured_at.elapsed().as_millis() as u64)
        } else {
            None
        };
        let frame_size = if self.is_connected() {
            self.cached_frame.as_ref().map(|f| [f.size.0, f.size.1])
        } else {
            None
        };
        let rev = env::var("KVM_BRIDGE_RUNTIME_REV").unwrap_or_else(|_| "rust-native".to_string());
        let mut obj = json!({
            "connected": self.is_connected(),
            "backend": self.backend_label(),
            "device": self.device_label(),
            "transport": self.transport_label(),
            "vision_policy": self.cfg.vision_policy.clone().unwrap_or_else(|| "ocr_first".to_string()),
            "control_mode": self.control_mode,
            "action_in_progress": false,
            "runtime_revision": rev,
            "frame_size": frame_size,
            "recorder": self.recorder.status_json(),
            "capabilities": [
                "multi_kvm_backend",
                "rust_native_daemon",
                "renewable_agent_lease",
                "teaching_tap_recorder"
            ],
            "status_schema": "kvm-bridge.gateway-status.v1",
            "authority": "kvm-bridge.gateway",
            "device_id": self.cfg.device_id,
            "control_owner": owner,
            "agent_lease_active": lease_active,
            "observed_at": now_iso_utc(),
            "freshness": { "scope": "gateway_local_state", "max_age_ms": 5000 },
            "frame_age_ms": frame_age_ms,
        });
        if include_manual_session {
            if let Some(sess) = &self.manual_owner {
                obj["manual_session"] = Value::String(sess.clone());
            }
        }
        obj
    }

    fn connect_backend(&mut self) -> Result<(), String> {
        let quality = self.cfg.jpeg_quality;
        match &mut self.backend {
            BackendImpl::Mock(m) => {
                m.connected = true;
                m.dirty_overlay = true;
                let (jpeg, size) = m.render_jpeg(quality)?;
                self.cached_frame = Some(CachedFrame {
                    captured_at: Instant::now(),
                    size,
                    jpeg,
                });
                Ok(())
            }
            BackendImpl::Vnc(v) => {
                v.connect()?;
                let (jpeg, size) = v.capture_jpeg()?;
                self.cached_frame = Some(CachedFrame {
                    captured_at: Instant::now(),
                    size,
                    jpeg,
                });
                Ok(())
            }
            BackendImpl::PiKvm(p) => {
                p.connect()?;
                let (jpeg, size) = p.capture_jpeg()?;
                self.cached_frame = Some(CachedFrame {
                    captured_at: Instant::now(),
                    size,
                    jpeg,
                });
                Ok(())
            }
        }
    }

    fn disconnect_backend(&mut self) {
        self.release_inputs();
        match &mut self.backend {
            BackendImpl::Mock(m) => {
                m.connected = false;
                m.button_down = false;
            }
            BackendImpl::Vnc(v) => v.disconnect(),
            BackendImpl::PiKvm(p) => p.connected = false,
        }
        self.cached_frame = None;
        self.manual_owner = None;
    }

    fn human_connect(&mut self) -> Result<Value, String> {
        self.agent_epoch += 1;
        self.agent_owner = None;
        self.manual_owner = None;
        self.release_inputs();
        self.set_control_mode("paused");
        self.connect_backend()?;
        Ok(self.status_payload(false))
    }

    fn human_control(&mut self, cmd: &str) -> Result<Value, String> {
        self.agent_epoch += 1;
        self.agent_owner = None;
        match cmd {
            "resume" => {
                self.manual_owner = None;
                self.release_inputs();
                self.set_control_mode("agent");
                Ok(self.status_payload(false))
            }
            "pause" => {
                self.manual_owner = None;
                self.release_inputs();
                self.set_control_mode("paused");
                Ok(self.status_payload(false))
            }
            "manual" => {
                let sess = random_hex(16)?;
                self.release_inputs();
                self.manual_owner = Some(sess);
                self.manual_seen = Instant::now();
                self.manual_sequence = 0;
                self.set_control_mode("manual");
                Ok(self.status_payload(true))
            }
            "handoff" => {
                self.disconnect_backend();
                self.set_control_mode("handoff");
                Ok(self.status_payload(false))
            }
            _ => Err("Unknown human control command.".to_string()),
        }
    }

    fn frame_snapshot(&mut self) -> Result<(Vec<u8>, u64), String> {
        if !self.is_connected() {
            self.cached_frame = None;
            return Err("Disconnected".to_string());
        }
        let refresh_needed = self
            .cached_frame
            .as_ref()
            .map(|f| f.captured_at.elapsed() >= Duration::from_millis(350))
            .unwrap_or(true);
        let quality = self.cfg.jpeg_quality;
        if refresh_needed
            || matches!(&self.backend, BackendImpl::Mock(m) if m.dirty_overlay)
        {
            let (jpeg, size) = match &mut self.backend {
                BackendImpl::Mock(m) => m.render_jpeg(quality)?,
                BackendImpl::Vnc(v) => v.capture_jpeg()?,
                BackendImpl::PiKvm(p) => p.capture_jpeg()?,
            };
            self.cached_frame = Some(CachedFrame {
                captured_at: Instant::now(),
                size,
                jpeg,
            });
        }
        let frame = self.cached_frame.as_ref().ok_or("No frame available")?;
        Ok((
            frame.jpeg.clone(),
            frame.captured_at.elapsed().as_millis() as u64,
        ))
    }

    fn manual_heartbeat(&mut self, session: Option<&str>) -> Result<Value, String> {
        let Some(owner) = session.filter(|s| !s.is_empty()) else {
            return Err("Manual session ended.".to_string());
        };
        if self.control_mode != "manual" || self.manual_owner.as_deref() != Some(owner) {
            return Err("Manual session ended.".to_string());
        }
        self.manual_seen = Instant::now();
        Ok(json!({ "alive": true }))
    }

    fn manual_release(&mut self, session: Option<&str>) -> Result<Value, String> {
        let Some(owner) = session.filter(|s| !s.is_empty()) else {
            return Err("Manual session ended.".to_string());
        };
        if self.manual_owner.as_deref() != Some(owner) {
            return Err("Manual session ended.".to_string());
        }
        self.release_inputs();
        Ok(json!({ "released": true }))
    }

    fn manual_input(
        &mut self,
        session: Option<&str>,
        seq: u64,
        event: &Value,
    ) -> Result<Value, String> {
        let Some(owner) = session.filter(|s| !s.is_empty()) else {
            return Err("Manual session ended.".to_string());
        };
        if self.control_mode != "manual" || self.manual_owner.as_deref() != Some(owner) {
            return Err("Manual session ended.".to_string());
        }
        if !self.is_connected() {
            return Err("Device is disconnected.".to_string());
        }
        if seq <= self.manual_sequence {
            return Err("Out-of-order manual input rejected.".to_string());
        }
        self.manual_sequence = seq;
        self.manual_seen = Instant::now();

        let kind = event.get("kind").and_then(|v| v.as_str()).unwrap_or("");
        let now_ms = now_epoch_ms();
        match kind {
            "key" => {
                let key = event
                    .get("key")
                    .and_then(|v| v.as_str())
                    .ok_or("Missing key code")?;
                let down = event.get("down").and_then(|v| v.as_bool()).unwrap_or(false);
                if down {
                    self.held_keys.insert(key.to_string());
                    self.recorder.push(RecorderEvent {
                        seq: 0,
                        kind: "key_press".to_string(),
                        x: None,
                        y: None,
                        button: None,
                        dy: None,
                        key_code: Some(key.to_string()),
                        timestamp_ms: now_ms,
                    });
                }
                match &mut self.backend {
                    BackendImpl::Mock(m) => {
                        m.dirty_overlay = true;
                    }
                    BackendImpl::Vnc(v) => v.send_key(key, down)?,
                    BackendImpl::PiKvm(p) => {
                        let path = format!(
                            "/api/hid/events/send_key?key={}&state={}",
                            key,
                            if down { "true" } else { "false" }
                        );
                        let _ = p.request("POST", &path)?;
                    }
                }
                if !down {
                    self.held_keys.remove(key);
                }
            }
            "move" | "button" | "wheel" => {
                let x = event.get("x").and_then(|v| v.as_i64()).unwrap_or(0) as i32;
                let y = event.get("y").and_then(|v| v.as_i64()).unwrap_or(0) as i32;
                let canonical_btn = match event.get("button").and_then(|v| v.as_str()).unwrap_or("left") {
                    "middle" => "middle",
                    "right" => "right",
                    _ => "left",
                };
                let btn_down = event.get("down").and_then(|v| v.as_bool()).unwrap_or(false);
                if kind == "button" && btn_down {
                    self.held_buttons.insert(canonical_btn.to_string());
                }
                match &mut self.backend {
                    BackendImpl::Mock(m) => {
                        m.pointer_x = x;
                        m.pointer_y = y;
                        if kind == "button" {
                            if btn_down {
                                m.button_down = true;
                            } else {
                                self.held_buttons.remove(canonical_btn);
                                m.button_down = !self.held_buttons.is_empty();
                            }
                            if btn_down && (66..=96).contains(&y) {
                                if (28..=124).contains(&x) {
                                    m.active_tab = 0;
                                } else if (140..=236).contains(&x) {
                                    m.active_tab = 1;
                                } else if (252..=364).contains(&x) {
                                    m.active_tab = 2;
                                } else if (384..=488).contains(&x) {
                                    m.saved_draft = true;
                                }
                            }
                        }
                        m.dirty_overlay = true;
                    }
                    BackendImpl::Vnc(v) => {
                        v.pointer_x = x.max(0) as u16;
                        v.pointer_y = y.max(0) as u16;
                        if kind == "button" {
                            let bit = match canonical_btn {
                                "middle" => 2u8,
                                "right" => 4u8,
                                _ => 1u8,
                            };
                            if btn_down {
                                v.button_mask |= bit;
                            } else {
                                v.button_mask &= !bit;
                            }
                            v.send_pointer()?;
                            if !btn_down {
                                self.held_buttons.remove(canonical_btn);
                            }
                        } else if kind == "wheel" {
                            let dy = event.get("dy").and_then(|v| v.as_i64()).unwrap_or(0) as i32;
                            let bit = if dy > 0 { 8u8 } else { 16u8 };
                            for _ in 0..dy.unsigned_abs().min(10) {
                                v.button_mask |= bit;
                                v.send_pointer()?;
                                v.button_mask &= !bit;
                                v.send_pointer()?;
                            }
                        } else {
                            v.send_pointer()?;
                        }
                    }
                    BackendImpl::PiKvm(p) => {
                        let (hx, hy) = p.hid_point(x, y);
                        let _ = p.request(
                            "POST",
                            &format!("/api/hid/events/send_mouse_move?to_x={hx}&to_y={hy}"),
                        )?;
                        if kind == "button" {
                            let _ = p.request(
                                "POST",
                                &format!(
                                    "/api/hid/events/send_mouse_button?button={canonical_btn}&state={}",
                                    if btn_down { "true" } else { "false" }
                                ),
                            )?;
                            if !btn_down {
                                self.held_buttons.remove(canonical_btn);
                            }
                        } else if kind == "wheel" {
                            let dy = event.get("dy").and_then(|v| v.as_i64()).unwrap_or(0);
                            let _ = p.request(
                                "POST",
                                &format!("/api/hid/events/send_mouse_wheel?delta_x=0&delta_y={dy}"),
                            )?;
                        }
                    }
                }
                if kind == "button"
                    && event.get("down").and_then(|v| v.as_bool()) == Some(true)
                {
                    let btn = event
                        .get("button")
                        .and_then(|v| v.as_str())
                        .unwrap_or("left")
                        .to_string();
                    self.recorder.push(RecorderEvent {
                        seq: 0,
                        kind: "click".to_string(),
                        x: Some(x),
                        y: Some(y),
                        button: Some(btn),
                        dy: None,
                        key_code: None,
                        timestamp_ms: now_ms,
                    });
                } else if kind == "wheel" {
                    let dy = event.get("dy").and_then(|v| v.as_i64()).unwrap_or(0) as i32;
                    self.recorder.push(RecorderEvent {
                        seq: 0,
                        kind: "scroll".to_string(),
                        x: Some(x),
                        y: Some(y),
                        button: None,
                        dy: Some(dy),
                        key_code: None,
                        timestamp_ms: now_ms,
                    });
                }
            }
            _ => return Err("Unsupported manual input kind.".to_string()),
        }
        Ok(json!({ "accepted": true, "sequence": seq }))
    }
}

fn random_hex(n_bytes: usize) -> Result<String, String> {
    let mut buf = vec![0u8; n_bytes];
    let mut urand = File::open("/dev/urandom").map_err(|e| e.to_string())?;
    urand.read_exact(&mut buf).map_err(|e| e.to_string())?;
    let mut out = String::with_capacity(n_bytes * 2);
    for b in buf {
        out.push_str(&format!("{b:02x}"));
    }
    Ok(out)
}

fn constant_time_eq(a: &[u8], b: &[u8]) -> bool {
    if a.len() != b.len() {
        return false;
    }
    let mut diff = 0u8;
    for (x, y) in a.iter().zip(b.iter()) {
        diff |= x ^ y;
    }
    diff == 0
}

fn now_epoch_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0)
}

fn now_iso_utc() -> String {
    let secs = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    format!("{secs}")
}

fn descriptor_path(profile: &Path) -> PathBuf {
    profile.with_extension("service.json")
}

fn lock_path(profile: &Path) -> PathBuf {
    profile.with_extension("service.lock")
}

fn atomic_write_json(dest: &Path, payload: &Value, mode: u32) -> Result<(), String> {
    if let Some(parent) = dest.parent() {
        fs::create_dir_all(parent).map_err(|e| e.to_string())?;
    }
    let tmp = dest.with_extension(format!("tmp.{}", std::process::id()));
    let bytes = serde_json::to_vec(payload).map_err(|e| e.to_string())?;
    let mut f = OpenOptions::new()
        .create(true)
        .write(true)
        .truncate(true)
        .mode(mode)
        .open(&tmp)
        .map_err(|e| e.to_string())?;
    f.write_all(&bytes).map_err(|e| e.to_string())?;
    f.sync_all().map_err(|e| e.to_string())?;
    let mut perms = f.metadata().map_err(|e| e.to_string())?.permissions();
    perms.set_mode(mode);
    fs::set_permissions(&tmp, perms).map_err(|e| e.to_string())?;
    fs::rename(&tmp, dest).map_err(|e| {
        let _ = fs::remove_file(&tmp);
        e.to_string()
    })
}

struct ExclusiveLock {
    _file: File,
}

impl ExclusiveLock {
    fn try_acquire(path: &Path) -> Result<Option<Self>, String> {
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent).map_err(|e| e.to_string())?;
        }
        let file = OpenOptions::new()
            .create(true)
            .read(true)
            .write(true)
            .truncate(false)
            .mode(0o600)
            .open(path)
            .map_err(|e| e.to_string())?;
        let rc = unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) };
        if rc != 0 {
            return Ok(None);
        }
        Ok(Some(Self { _file: file }))
    }
}

struct HttpRequest {
    method: String,
    path: String,
    query: String,
    host: String,
    auth: String,
    origin: String,
    body: Vec<u8>,
}

fn read_http_request(stream: &mut TcpStream) -> Option<HttpRequest> {
    let _ = stream.set_read_timeout(Some(Duration::from_secs(5)));
    let mut reader = BufReader::new(stream);
    let mut req_line = String::new();
    if reader.read_line(&mut req_line).ok()? == 0 {
        return None;
    }
    let mut parts = req_line.trim().split_whitespace();
    let method = parts.next()?.to_string();
    let full_target = parts.next()?;
    let (path, query) = match full_target.split_once('?') {
        Some((p, q)) => (p.to_string(), q.to_string()),
        None => (full_target.to_string(), String::new()),
    };

    let mut host = String::new();
    let mut auth = String::new();
    let mut origin = String::new();
    let mut content_len = 0usize;

    loop {
        let mut line = String::new();
        let n = reader.read_line(&mut line).ok()?;
        if n == 0 || line == "\r\n" || line == "\n" {
            break;
        }
        if let Some((k, v)) = line.split_once(':') {
            let val = v.trim();
            if k.eq_ignore_ascii_case("host") {
                host = val.to_string();
            } else if k.eq_ignore_ascii_case("authorization") {
                auth = val.to_string();
            } else if k.eq_ignore_ascii_case("origin") {
                origin = val.to_string();
            } else if k.eq_ignore_ascii_case("content-length") {
                content_len = val.parse().unwrap_or(0);
            }
        }
    }
    if content_len > 65536 {
        return None;
    }
    let mut body = vec![0u8; content_len];
    if content_len > 0 {
        reader.read_exact(&mut body).ok()?;
    }
    Some(HttpRequest {
        method,
        path,
        query,
        host,
        auth,
        origin,
        body,
    })
}

fn write_http_response(
    stream: &mut TcpStream,
    status: u16,
    content_type: &str,
    extra_headers: &[(&str, &str)],
    body: &[u8],
) {
    let reason = match status {
        200 => "OK",
        400 => "Bad Request",
        401 => "Unauthorized",
        403 => "Forbidden",
        404 => "Not Found",
        409 => "Conflict",
        _ => "Internal Server Error",
    };
    let mut hdr = format!(
        "HTTP/1.1 {status} {reason}\r\n\
         Content-Type: {content_type}\r\n\
         Content-Length: {}\r\n\
         Cache-Control: no-store\r\n\
         Referrer-Policy: no-referrer\r\n\
         X-Content-Type-Options: nosniff\r\n\
         X-Frame-Options: DENY\r\n\
         Connection: close\r\n",
        body.len()
    );
    for (k, v) in extra_headers {
        hdr.push_str(&format!("{k}: {v}\r\n"));
    }
    hdr.push_str("\r\n");
    let _ = stream.set_write_timeout(Some(Duration::from_secs(5)));
    let _ = stream.write_all(hdr.as_bytes());
    let _ = stream.write_all(body);
    let _ = stream.flush();
}

fn write_json(stream: &mut TcpStream, status: u16, val: &Value) {
    let bytes = serde_json::to_vec(val).unwrap_or_else(|_| b"{}".to_vec());
    write_http_response(stream, status, "application/json", &[], &bytes);
}

fn handle_client(
    mut stream: TcpStream,
    state: &Arc<Mutex<GatewayState>>,
    expected_host: &str,
    expected_origin: &str,
    expected_bearer: &str,
) {
    let Some(req) = read_http_request(&mut stream) else {
        return;
    };
    if req.host != expected_host {
        write_json(&mut stream, 403, &json!({ "error": "Forbidden host" }));
        return;
    }
    if req.path.starts_with("/api/") {
        if !constant_time_eq(req.auth.as_bytes(), expected_bearer.as_bytes()) {
            write_json(&mut stream, 401, &json!({ "error": "Unauthorized" }));
            return;
        }
        if req.method == "POST" && req.origin != expected_origin {
            write_json(&mut stream, 403, &json!({ "error": "Forbidden origin" }));
            return;
        }
    }

    let body_json: Value = if req.body.is_empty() {
        json!({})
    } else {
        match serde_json::from_slice(&req.body) {
            Ok(v) => v,
            Err(_) => {
                write_json(&mut stream, 400, &json!({ "error": "Invalid JSON body." }));
                return;
            }
        }
    };

    let mut guard = match state.lock() {
        Ok(g) => g,
        Err(poisoned) => poisoned.into_inner(),
    };
    guard.expire_manual_if_stale(Duration::from_secs(3));

    match (req.method.as_str(), req.path.as_str()) {
        ("GET", "/api/status") => {
            let payload = guard.status_payload(false);
            write_json(&mut stream, 200, &payload);
        }
        ("GET", "/api/frame") => match guard.frame_snapshot() {
            Ok((jpeg, age_ms)) => {
                let age_str = age_ms.to_string();
                write_http_response(
                    &mut stream,
                    200,
                    "image/jpeg",
                    &[("X-Frame-Age-Ms", &age_str)],
                    &jpeg,
                );
            }
            Err(err) => write_json(&mut stream, 409, &json!({ "error": err })),
        },
        ("POST", "/api/control/pause") => match guard.human_control("pause") {
            Ok(v) => write_json(&mut stream, 200, &v),
            Err(e) => write_json(&mut stream, 409, &json!({ "error": e })),
        },
        ("POST", "/api/control/resume") => match guard.human_control("resume") {
            Ok(v) => write_json(&mut stream, 200, &v),
            Err(e) => write_json(&mut stream, 409, &json!({ "error": e })),
        },
        ("POST", "/api/control/handoff") => match guard.human_control("handoff") {
            Ok(v) => write_json(&mut stream, 200, &v),
            Err(e) => write_json(&mut stream, 409, &json!({ "error": e })),
        },
        ("POST", "/api/native/connect") => match guard.human_connect() {
            Ok(v) => write_json(&mut stream, 200, &v),
            Err(e) => write_json(&mut stream, 409, &json!({ "error": e })),
        },
        ("POST", "/api/native/manual") => match guard.human_control("manual") {
            Ok(v) => write_json(&mut stream, 200, &v),
            Err(e) => write_json(&mut stream, 409, &json!({ "error": e })),
        },
        ("POST", "/api/native/heartbeat") => {
            let sess = body_json.get("session").and_then(|v| v.as_str());
            match guard.manual_heartbeat(sess) {
                Ok(v) => write_json(&mut stream, 200, &v),
                Err(e) => write_json(&mut stream, 409, &json!({ "error": e })),
            }
        }
        ("POST", "/api/native/release") => {
            let sess = body_json.get("session").and_then(|v| v.as_str());
            match guard.manual_release(sess) {
                Ok(v) => write_json(&mut stream, 200, &v),
                Err(e) => write_json(&mut stream, 409, &json!({ "error": e })),
            }
        }
        ("POST", "/api/native/input") => {
            let sess = body_json.get("session").and_then(|v| v.as_str());
            let Some(seq) = body_json.get("sequence").and_then(|v| v.as_u64()) else {
                write_json(&mut stream, 400, &json!({ "error": "Invalid native input." }));
                return;
            };
            let ev = body_json.get("event").cloned().unwrap_or_else(|| json!({}));
            match guard.manual_input(sess, seq, &ev) {
                Ok(v) => write_json(&mut stream, 200, &v),
                Err(e) => write_json(&mut stream, 409, &json!({ "error": e })),
            }
        }
        ("GET", "/api/recorder/events") => {
            let since = req
                .query
                .split('&')
                .find_map(|kv| kv.strip_prefix("since_seq="))
                .and_then(|v| v.parse::<u64>().ok())
                .unwrap_or(0);
            let mut out = guard.recorder.status_json();
            out["events"] = serde_json::to_value(guard.recorder.list_since(since))
                .unwrap_or_else(|_| json!([]));
            write_json(&mut stream, 200, &out);
        }
        ("POST", "/api/recorder/toggle") => {
            let next = body_json
                .get("enabled")
                .and_then(|v| v.as_bool())
                .unwrap_or(!guard.recorder.enabled);
            let res = guard.recorder.set_enabled(next);
            write_json(&mut stream, 200, &res);
        }
        ("POST", "/api/recorder/clear") => {
            let res = guard.recorder.clear();
            write_json(&mut stream, 200, &res);
        }
        ("POST", "/api/rpc") => {
            let method = body_json.get("method").and_then(|v| v.as_str()).unwrap_or("");
            let owner = body_json.get("owner").and_then(|v| v.as_str());
            match method {
                "status" => {
                    let payload = guard.status_payload(false);
                    write_json(&mut stream, 200, &payload);
                }
                "preview_info" => {
                    let tok = expected_bearer.strip_prefix("Bearer ").unwrap_or("");
                    write_json(
                        &mut stream,
                        200,
                        &json!({
                            "url": format!("{expected_origin}/#token={tok}"),
                            "read_only_video": true,
                            "refresh_interval_ms": 500,
                            "controls": ["pause", "resume", "handoff", "record"],
                        }),
                    );
                }
                "agent_acquire" => {
                    if guard.control_mode != "agent" {
                        write_json(
                            &mut stream,
                            409,
                            &json!({ "error": "Human paused or took over control. Do not resume Agent input." }),
                        );
                        return;
                    }
                    let Some(ow) = owner.filter(|s| s.len() == 32) else {
                        write_json(&mut stream, 400, &json!({ "error": "Invalid agent owner." }));
                        return;
                    };
                    if guard.agent_lease_active() && guard.agent_owner.as_deref() != Some(ow) {
                        write_json(
                            &mut stream,
                            409,
                            &json!({ "error": "Another Agent task owns KVM input." }),
                        );
                        return;
                    }
                    guard.agent_owner = Some(ow.to_string());
                    guard.agent_lease_epoch = guard.agent_epoch;
                    guard.agent_deadline = Some(Instant::now() + Duration::from_secs(60));
                    write_json(&mut stream, 200, &json!({ "acquired": true, "lease_seconds": 60 }));
                }
                "agent_release" => {
                    if guard.agent_owner.is_some() && guard.agent_owner.as_deref() == owner {
                        guard.agent_owner = None;
                        write_json(&mut stream, 200, &json!({ "released": true }));
                    } else {
                        write_json(&mut stream, 200, &json!({ "released": false }));
                    }
                }
                "connect" => {
                    if guard.control_mode != "agent" {
                        write_json(
                            &mut stream,
                            409,
                            &json!({ "error": "Human paused or took over control. Do not resume Agent input." }),
                        );
                        return;
                    }
                    match guard.connect_backend() {
                        Ok(()) => {
                            let payload = guard.status_payload(false);
                            write_json(&mut stream, 200, &payload);
                        }
                        Err(e) => write_json(&mut stream, 409, &json!({ "error": e })),
                    }
                }
                "disconnect" => {
                    if guard.control_mode == "manual" {
                        write_json(
                            &mut stream,
                            409,
                            &json!({ "error": "Manual user owns control; disconnect from the native console." }),
                        );
                        return;
                    }
                    guard.disconnect_backend();
                    guard.agent_owner = None;
                    write_json(
                        &mut stream,
                        200,
                        &json!({ "connected": false, "release_unconfirmed": [] }),
                    );
                }
                "recorder_events" => {
                    let since = body_json
                        .get("kwargs")
                        .and_then(|k| k.get("since_seq"))
                        .and_then(|v| v.as_u64())
                        .unwrap_or(0);
                    let mut out = guard.recorder.status_json();
                    out["events"] = serde_json::to_value(guard.recorder.list_since(since))
                        .unwrap_or_else(|_| json!([]));
                    write_json(&mut stream, 200, &out);
                }
                "recorder_toggle" => {
                    let enabled = body_json
                        .get("kwargs")
                        .and_then(|k| k.get("enabled"))
                        .and_then(|v| v.as_bool())
                        .unwrap_or(true);
                    let res = guard.recorder.set_enabled(enabled);
                    write_json(&mut stream, 200, &res);
                }
                "recorder_clear" => {
                    let res = guard.recorder.clear();
                    write_json(&mut stream, 200, &res);
                }
                _ => write_json(
                    &mut stream,
                    409,
                    &json!({ "error": format!("RPC method '{method}' requires optional Python OCR/WebRTC extension.") }),
                ),
            }
        }
        ("POST", "/api/shutdown") => {
            if guard.is_connected() {
                write_json(
                    &mut stream,
                    409,
                    &json!({ "error": "Disconnect before replacing the service." }),
                );
            } else {
                STOP_REQUESTED.store(true, Ordering::SeqCst);
                write_json(&mut stream, 200, &json!({ "stopping": true }));
            }
        }
        _ => write_json(&mut stream, 404, &json!({ "error": "Not found" })),
    }
}

fn check_descriptor_healthy(profile: &Path) -> bool {
    let desc_file = descriptor_path(profile);
    let Ok(txt) = fs::read_to_string(&desc_file) else {
        return false;
    };
    let Ok(val) = serde_json::from_str::<Value>(&txt) else {
        return false;
    };
    let Some(origin) = val.get("origin").and_then(|v| v.as_str()) else {
        return false;
    };
    let Some(token) = val.get("token").and_then(|v| v.as_str()) else {
        return false;
    };
    let Some(host_port) = origin.strip_prefix("http://") else {
        return false;
    };
    let Ok(addr) = host_port.parse() else {
        return false;
    };
    let Ok(mut sock) = TcpStream::connect_timeout(&addr, Duration::from_millis(600)) else {
        return false;
    };
    let _ = sock.set_read_timeout(Some(Duration::from_millis(800)));
    let _ = sock.set_write_timeout(Some(Duration::from_millis(800)));
    let req = format!(
        "GET /api/status HTTP/1.1\r\nHost: {host_port}\r\nAuthorization: Bearer {token}\r\nConnection: close\r\n\r\n"
    );
    if sock.write_all(req.as_bytes()).is_err() {
        return false;
    }
    let mut resp = String::new();
    let _ = sock.read_to_string(&mut resp);
    resp.starts_with("HTTP/1.1 200")
}

fn ensure_daemon(profile: &Path) -> Result<(), String> {
    if !profile.is_file() {
        return Err(format!("Profile does not exist: {}", profile.display()));
    }
    if check_descriptor_healthy(profile) {
        return Ok(());
    }
    let exe = env::current_exe().map_err(|e| e.to_string())?;
    let mut cmd = Command::new(exe);
    cmd.arg("--profile")
        .arg(profile)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    unsafe {
        use std::os::unix::process::CommandExt;
        cmd.pre_exec(|| {
            libc::setsid();
            Ok(())
        });
    }
    cmd.spawn()
        .map_err(|e| format!("Failed to spawn kvm-bridge-daemon: {e}"))?;

    let deadline = Instant::now() + Duration::from_secs(8);
    while Instant::now() < deadline {
        if check_descriptor_healthy(profile) {
            return Ok(());
        }
        thread::sleep(Duration::from_millis(60));
    }
    Err("kvm-bridge-daemon did not become healthy within 8s".to_string())
}

fn serve_forever(profile: &Path) -> Result<(), String> {
    let txt = fs::read_to_string(profile)
        .map_err(|e| format!("Cannot read profile {}: {e}", profile.display()))?;
    let cfg: DeviceProfile =
        serde_json::from_str(&txt).map_err(|e| format!("Invalid profile JSON: {e}"))?;

    let Some(_lock) = ExclusiveLock::try_acquire(&lock_path(profile))? else {
        return Ok(());
    };

    unsafe {
        libc::signal(
            libc::SIGTERM,
            handle_shutdown_signal as *const () as libc::sighandler_t,
        );
        libc::signal(
            libc::SIGINT,
            handle_shutdown_signal as *const () as libc::sighandler_t,
        );
    }

    let listener = TcpListener::bind("127.0.0.1:0").map_err(|e| e.to_string())?;
    listener
        .set_nonblocking(true)
        .map_err(|e| e.to_string())?;
    let port = listener.local_addr().map_err(|e| e.to_string())?.port();
    let host_hdr = format!("127.0.0.1:{port}");
    let origin = format!("http://127.0.0.1:{port}");
    let token = random_hex(32)?;
    let bearer = format!("Bearer {token}");

    let rev = env::var("KVM_BRIDGE_RUNTIME_REV").unwrap_or_else(|_| "rust-native".to_string());
    let desc = descriptor_path(profile);
    atomic_write_json(
        &desc,
        &json!({
            "origin": origin,
            "token": token,
            "pid": std::process::id(),
            "revision": rev,
        }),
        0o600,
    )?;

    let state = Arc::new(Mutex::new(GatewayState::new(profile.to_path_buf(), cfg)));
    let watchdog_state = Arc::clone(&state);
    thread::spawn(move || {
        while !STOP_REQUESTED.load(Ordering::Relaxed) {
            thread::sleep(Duration::from_millis(500));
            if let Ok(mut g) = watchdog_state.lock() {
                g.expire_manual_if_stale(Duration::from_secs(3));
            }
        }
    });

    while !STOP_REQUESTED.load(Ordering::Relaxed) {
        match listener.accept() {
            Ok((stream, _)) => {
                let st = Arc::clone(&state);
                let eh = host_hdr.clone();
                let eo = origin.clone();
                let eb = bearer.clone();
                thread::spawn(move || handle_client(stream, &st, &eh, &eo, &eb));
            }
            Err(ref e) if e.kind() == std::io::ErrorKind::WouldBlock => {
                thread::sleep(Duration::from_millis(25));
            }
            Err(_) => {
                thread::sleep(Duration::from_millis(50));
            }
        }
    }

    if let Ok(mut g) = state.lock() {
        g.disconnect_backend();
    }
    let _ = fs::remove_file(&desc);
    Ok(())
}

fn default_profile_path() -> PathBuf {
    if let Ok(p) = env::var("KVM_BRIDGE_PROFILE").or_else(|_| env::var("GLKVM_PROFILE")) {
        if !p.trim().is_empty() {
            return PathBuf::from(p);
        }
    }
    let home = env::var("HOME").unwrap_or_else(|_| "/tmp".to_string());
    PathBuf::from(home).join(".config/kvm-bridge/device.json")
}

fn main() {
    let args: Vec<String> = env::args().skip(1).collect();
    let mut ensure = false;
    let mut profile: Option<PathBuf> = None;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--ensure" => {
                ensure = true;
                i += 1;
            }
            "--profile" if i + 1 < args.len() => {
                profile = Some(PathBuf::from(&args[i + 1]));
                i += 2;
            }
            arg if arg.starts_with("--profile=") => {
                profile = Some(PathBuf::from(&arg["--profile=".len()..]));
                i += 1;
            }
            "--version" | "-V" => {
                println!("kvm-bridge-daemon {}", env!("CARGO_PKG_VERSION"));
                return;
            }
            "--help" | "-h" => {
                println!("usage: kvm-bridge-daemon [--ensure] [--profile /abs/path/device.json]");
                return;
            }
            _ => i += 1,
        }
    }
    let resolved = profile.unwrap_or_else(default_profile_path);
    let res = if ensure {
        ensure_daemon(&resolved)
    } else {
        serve_forever(&resolved)
    };
    if let Err(err) = res {
        eprintln!("kvm-bridge-daemon: {err}");
        std::process::exit(1);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_profile_dir(tag: &str) -> PathBuf {
        let dir = env::temp_dir().join(format!(
            "kvm-bridge-daemon-{tag}-{}-{}",
            std::process::id(),
            now_epoch_ms()
        ));
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn sm_r4_concurrent_flock_contention_allows_single_writer() {
        let dir = temp_profile_dir("flock");
        let lock_file = dir.join("device.service.lock");
        let first = ExclusiveLock::try_acquire(&lock_file).unwrap();
        assert!(first.is_some(), "first writer must acquire flock");
        let second = ExclusiveLock::try_acquire(&lock_file).unwrap();
        assert!(second.is_none(), "concurrent writer must be rejected cleanly");
        drop(first);
        let third = ExclusiveLock::try_acquire(&lock_file).unwrap();
        assert!(third.is_some(), "flock must be re-acquirable after holder exits");
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn sm_r4_manual_heartbeat_timeout_and_out_of_order_rejection() {
        let dir = temp_profile_dir("manual-lease");
        let profile = dir.join("device.json");
        fs::write(&profile, r#"{"backend":"mock","device_name":"TestMock"}"#).unwrap();
        let cfg: DeviceProfile =
            serde_json::from_str(&fs::read_to_string(&profile).unwrap()).unwrap();
        let mut st = GatewayState::new(profile, cfg);

        st.human_connect().unwrap();
        let manual = st.human_control("manual").unwrap();
        let sess = manual["manual_session"].as_str().unwrap().to_string();

        // Sequence 2 succeeds, late/out-of-order sequence 1 is rejected
        st.manual_input(
            Some(&sess),
            2,
            &json!({"kind": "move", "x": 120, "y": 80}),
        )
        .unwrap();
        assert!(
            st.manual_input(
                Some(&sess),
                1,
                &json!({"kind": "move", "x": 100, "y": 80}),
            )
            .is_err(),
            "late lower sequence must be rejected"
        );

        // Simulate mid-flight heartbeat timeout -> transitions monotonically to paused
        st.expire_manual_if_stale(Duration::ZERO);
        assert_eq!(st.control_mode, "paused");
        assert!(
            st.manual_input(
                Some(&sess),
                3,
                &json!({"kind": "move", "x": 140, "y": 80}),
            )
            .is_err(),
            "post-expiry manual event must leave paused state intact"
        );
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn sm_r4_agent_epoch_monotonicity_invalidates_stale_agent_lease() {
        let dir = temp_profile_dir("agent-epoch");
        let profile = dir.join("device.json");
        fs::write(&profile, r#"{"backend":"mock"}"#).unwrap();
        let cfg: DeviceProfile =
            serde_json::from_str(&fs::read_to_string(&profile).unwrap()).unwrap();
        let mut st = GatewayState::new(profile, cfg);

        st.human_control("resume").unwrap();
        st.agent_owner = Some("a".repeat(32));
        st.agent_lease_epoch = st.agent_epoch;
        st.agent_deadline = Some(Instant::now() + Duration::from_secs(60));
        assert!(st.agent_lease_active());

        // Human pause bumps agent_epoch and immediately revokes agent lease
        st.human_control("pause").unwrap();
        assert!(!st.agent_lease_active());
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn inv_s08_14_expire_manual_releases_held_mock_and_vnc_inputs() {
        let dir = temp_profile_dir("deadman-release");
        let profile = dir.join("device.json");
        fs::write(&profile, r#"{"backend":"mock","device_name":"TestMock"}"#).unwrap();
        let cfg: DeviceProfile =
            serde_json::from_str(&fs::read_to_string(&profile).unwrap()).unwrap();
        let mut st = GatewayState::new(profile.clone(), cfg);

        st.human_connect().unwrap();
        let manual = st.human_control("manual").unwrap();
        let sess = manual["manual_session"].as_str().unwrap().to_string();

        st.manual_input(
            Some(&sess),
            1,
            &json!({"kind": "button", "x": 100, "y": 100, "button": "left", "down": true}),
        )
        .unwrap();
        st.manual_input(
            Some(&sess),
            2,
            &json!({"kind": "key", "key": "ShiftLeft", "down": true}),
        )
        .unwrap();
        assert!(matches!(&st.backend, BackendImpl::Mock(m) if m.button_down));
        assert!(st.held_buttons.contains("left"));
        assert!(st.held_keys.contains("ShiftLeft"));

        st.expire_manual_if_stale(Duration::ZERO);
        assert_eq!(st.control_mode, "paused");
        assert!(matches!(&st.backend, BackendImpl::Mock(m) if !m.button_down));
        assert!(st.held_buttons.is_empty());
        assert!(st.held_keys.is_empty());

        // Verify VNC session sends key-up and pointer-up on expire_manual_if_stale
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let addr = listener.local_addr().unwrap();
        let client_stream = TcpStream::connect(addr).unwrap();
        let (mut server_stream, _) = listener.accept().unwrap();
        let _ = server_stream.set_read_timeout(Some(Duration::from_secs(2)));

        let vnc_cfg: DeviceProfile = serde_json::from_value(json!({
            "backend": "vnc",
            "host": "127.0.0.1",
            "port": addr.port(),
            "resolution": [800, 600]
        }))
        .unwrap();
        let mut vnc_st = GatewayState::new(profile, vnc_cfg);
        if let BackendImpl::Vnc(v) = &mut vnc_st.backend {
            v.stream = Some(client_stream);
        }
        let vnc_manual = vnc_st.human_control("manual").unwrap();
        let vnc_sess = vnc_manual["manual_session"].as_str().unwrap().to_string();
        vnc_st
            .manual_input(
                Some(&vnc_sess),
                1,
                &json!({"kind": "button", "x": 40, "y": 50, "button": "left", "down": true}),
            )
            .unwrap();
        vnc_st
            .manual_input(
                Some(&vnc_sess),
                2,
                &json!({"kind": "key", "key": "KeyA", "down": true}),
            )
            .unwrap();
        assert!(matches!(&vnc_st.backend, BackendImpl::Vnc(v) if v.button_mask == 1));

        // Drain initial press messages (6-byte pointer + 8-byte key = 14 bytes)
        let mut init_buf = [0u8; 14];
        server_stream.read_exact(&mut init_buf).unwrap();

        vnc_st.expire_manual_if_stale(Duration::ZERO);
        assert_eq!(vnc_st.control_mode, "paused");
        assert!(matches!(&vnc_st.backend, BackendImpl::Vnc(v) if v.button_mask == 0));
        assert!(vnc_st.held_buttons.is_empty());
        assert!(vnc_st.held_keys.is_empty());

        // Expect key-up (8 bytes: msg[0]=4, msg[1]=0) and pointer-up (6 bytes: msg[0]=5, msg[1]=0)
        let mut rel_buf = [0u8; 14];
        server_stream.read_exact(&mut rel_buf).unwrap();
        assert_eq!(rel_buf[0], 4);
        assert_eq!(rel_buf[1], 0);
        assert_eq!(rel_buf[8], 5);
        assert_eq!(rel_buf[9], 0);

        let _ = fs::remove_dir_all(&dir);
    }
}
