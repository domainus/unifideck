//! Gamepad-friendly pairing helpers:
//! - UDP LAN discovery beacon (port 11205) so Decks find TrueNAS / other Decks by name
//! - Constant-time, rate-limited 6-digit PIN handoff over HTTP (port 9877)
//! - Temporary 3-minute phone/browser web paste server + inline SVG QR code

use std::collections::HashMap;
use std::fs;
use std::io::Read;
use std::net::{IpAddr, Ipv4Addr, SocketAddr, UdpSocket as StdUdpSocket};
use std::path::Path;
use std::sync::Arc;
use std::time::{Duration, Instant};

use anyhow::{anyhow, Context, Result};
use axum::extract::{Form, Path as AxumPath, State};
use axum::http::StatusCode;
use axum::response::{Html, IntoResponse, Response};
use axum::routing::{get, post};
use axum::{Json, Router};
use qrcode::render::svg;
use qrcode::QrCode;
use serde::{Deserialize, Serialize};
use tokio::net::{TcpListener, UdpSocket};
use tokio::sync::{Mutex, RwLock};
use tokio::task::JoinHandle;
use tracing::{info, warn};

use crate::node::IrohNode;

pub const DISCOVERY_PORT: u16 = 11205;
pub const DEFAULT_PAIR_PORT: u16 = 9877;
const MAX_PIN_ATTEMPTS: u32 = 5;
const RATE_LIMIT_WINDOW: Duration = Duration::from_secs(300);

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DiscoveredPeer {
    pub name: String,
    pub host: String,
    pub pair_port: u16,
    pub mode: String,
    pub node_id: String,
    pub pin_active: bool,
}

#[derive(Debug, Serialize, Deserialize)]
struct BeaconMessage {
    #[serde(rename = "type")]
    kind: String,
    #[serde(default)]
    name: String,
    #[serde(default)]
    pair_port: u16,
    #[serde(default)]
    mode: String,
    #[serde(default)]
    node_id: String,
    #[serde(default)]
    pin_active: bool,
}

#[derive(Debug, Clone, Serialize)]
pub struct PinSessionInfo {
    pub active: bool,
    pub pin: String,
    pub port: u16,
    pub hosts: Vec<String>,
    pub expires_in_s: u64,
}

#[derive(Debug, Clone, Serialize)]
pub struct WebPairInfo {
    pub active: bool,
    pub url: String,
    pub qr_svg: String,
    pub expires_in_s: u64,
}

struct ActivePinState {
    pin: String,
    expires_at: Option<Instant>,
    failed_attempts: u32,
    window_start: Instant,
    task: Option<JoinHandle<()>>,
}

struct ActiveWebState {
    task: Option<JoinHandle<()>>,
}

pub struct PairingManager {
    node: Arc<IrohNode>,
    pin_state: Arc<Mutex<Option<ActivePinState>>>,
    web_state: Arc<Mutex<Option<ActiveWebState>>>,
    beacon_pair_port: Arc<RwLock<Option<u16>>>,
}

fn random_bytes<const N: usize>() -> Result<[u8; N]> {
    let mut buf = [0u8; N];
    let mut f = fs::File::open("/dev/urandom").context("open /dev/urandom")?;
    f.read_exact(&mut buf).context("read /dev/urandom")?;
    Ok(buf)
}

pub fn generate_pin() -> Result<String> {
    let raw = random_bytes::<4>()?;
    let val = u32::from_le_bytes(raw) % 1_000_000;
    Ok(format!("{val:06}"))
}

fn generate_token() -> Result<String> {
    let raw = random_bytes::<12>()?;
    Ok(hex::encode(raw))
}

/// Constant-time byte slice equality for PIN / token verification.
pub fn constant_time_eq(a: &[u8], b: &[u8]) -> bool {
    if a.len() != b.len() {
        return false;
    }
    let mut diff = 0u8;
    for (x, y) in a.iter().zip(b.iter()) {
        diff |= x ^ y;
    }
    diff == 0
}

pub fn render_qr_svg(content: &str) -> Result<String> {
    let code = QrCode::new(content.as_bytes()).context("encode QR")?;
    let image = code
        .render::<svg::Color>()
        .min_dimensions(200, 200)
        .dark_color(svg::Color("#111111"))
        .light_color(svg::Color("#ffffff"))
        .quiet_zone(true)
        .build();
    Ok(image)
}

pub fn detect_lan_ipv4() -> Vec<String> {
    let mut ips = Vec::new();
    // UDP connect trick (no packets sent) discovers the primary default-route LAN IP.
    for probe in ["1.1.1.1:80", "10.0.0.1:80", "172.16.0.1:80"] {
        if let Ok(sock) = StdUdpSocket::bind("0.0.0.0:0") {
            if sock.connect(probe).is_ok() {
                if let Ok(local) = sock.local_addr() {
                    if let IpAddr::V4(v4) = local.ip() {
                        if !v4.is_loopback() && !v4.is_unspecified() {
                            let s = v4.to_string();
                            if !ips.contains(&s) {
                                ips.push(s);
                            }
                        }
                    }
                }
            }
        }
    }
    if ips.is_empty() {
        ips.push("127.0.0.1".to_string());
    }
    ips
}

fn host_display_name() -> String {
    if let Ok(name) = std::env::var("UNIFIDECK_IROH_DEVICE_NAME") {
        let t = name.trim();
        if !t.is_empty() {
            return t.to_string();
        }
    }
    if let Ok(name) = fs::read_to_string("/etc/hostname") {
        let t = name.trim();
        if !t.is_empty() {
            return t.to_string();
        }
    }
    std::env::var("HOSTNAME").unwrap_or_else(|_| "unifideck".to_string())
}

pub fn load_or_create_seed_pin(data_dir: &Path, env_pin: Option<&str>) -> Result<String> {
    if let Some(p) = env_pin {
        let clean: String = p.chars().filter(|c| c.is_ascii_digit()).collect();
        if clean.len() == 6 {
            return Ok(clean);
        }
    }
    let path = data_dir.join("pairing-pin.txt");
    if path.is_file() {
        let existing: String = fs::read_to_string(&path)?
            .chars()
            .filter(|c| c.is_ascii_digit())
            .collect();
        if existing.len() == 6 {
            return Ok(existing);
        }
    }
    let pin = generate_pin()?;
    fs::write(&path, format!("{pin}\n"))?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(&path, fs::Permissions::from_mode(0o600));
    }
    Ok(pin)
}

#[derive(Deserialize)]
struct ExchangeRequest {
    pin: String,
}

#[derive(Clone)]
struct PinHttpState {
    node: Arc<IrohNode>,
    pin_state: Arc<Mutex<Option<ActivePinState>>>,
}

async fn handle_pin_exchange(
    State(st): State<PinHttpState>,
    Json(req): Json<ExchangeRequest>,
) -> Response {
    let submitted: String = req.pin.chars().filter(|c| c.is_ascii_digit()).collect();
    {
        let mut guard = st.pin_state.lock().await;
        let Some(active) = guard.as_mut() else {
            return (
                StatusCode::SERVICE_UNAVAILABLE,
                Json(serde_json::json!({"ok": false, "error": "pairing_closed"})),
            )
                .into_response();
        };
        if let Some(exp) = active.expires_at {
            if Instant::now() > exp {
                return (
                    StatusCode::GONE,
                    Json(serde_json::json!({"ok": false, "error": "pin_expired"})),
                )
                    .into_response();
            }
        }
        if active.window_start.elapsed() > RATE_LIMIT_WINDOW {
            active.failed_attempts = 0;
            active.window_start = Instant::now();
        }
        if active.failed_attempts >= MAX_PIN_ATTEMPTS {
            return (
                StatusCode::TOO_MANY_REQUESTS,
                Json(serde_json::json!({"ok": false, "error": "too_many_attempts"})),
            )
                .into_response();
        }
        if !constant_time_eq(submitted.as_bytes(), active.pin.as_bytes()) {
            active.failed_attempts += 1;
            return (
                StatusCode::UNAUTHORIZED,
                Json(serde_json::json!({"ok": false, "error": "invalid_pin"})),
            )
                .into_response();
        }
    }

    let status = st.node.status().await;
    match status.ticket {
        Some(ticket) if !ticket.is_empty() => {
            Json(serde_json::json!({"ok": true, "ticket": ticket, "doc_id": status.doc_id}))
                .into_response()
        }
        _ => (
            StatusCode::CONFLICT,
            Json(serde_json::json!({"ok": false, "error": "not_paired"})),
        )
            .into_response(),
    }
}

#[derive(Clone)]
struct WebPairHttpState {
    node: Arc<IrohNode>,
    token: String,
    web_state: Arc<Mutex<Option<ActiveWebState>>>,
}

#[derive(Deserialize)]
struct WebPairForm {
    ticket: Option<String>,
    host: Option<String>,
    port: Option<u16>,
    pin: Option<String>,
}

fn web_pair_html(token: &str, message: Option<&str>, is_error: bool) -> String {
    let banner = match message {
        Some(msg) if is_error => format!(
            "<div style='background:#5c1d1d;color:#ffd6d6;padding:12px;border-radius:8px;margin-bottom:16px;'>{msg}</div>"
        ),
        Some(msg) => format!(
            "<div style='background:#1b4d2b;color:#d6ffe0;padding:12px;border-radius:8px;margin-bottom:16px;'>{msg}</div>"
        ),
        None => String::new(),
    };
    format!(
        r#"<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Unifideck Peer Save Sync Pairing</title>
<style>
body{{font-family:-apple-system,BlinkMacSystemFont,sans-serif;background:#11161d;color:#eef2f7;margin:0;padding:24px;}}
.card{{max-width:480px;margin:0 auto;background:#1a222d;padding:20px;border-radius:12px;}}
h1{{font-size:20px;margin:0 0 8px;}} p{{color:#a9b4c2;font-size:14px;}}
label{{display:block;font-size:13px;margin:12px 0 4px;color:#cdd6e2;}}
textarea,input{{width:100%;box-sizing:border-box;padding:10px;border-radius:8px;border:1px solid #303d4f;background:#0e1319;color:#fff;font-family:monospace;font-size:13px;}}
button{{width:100%;margin-top:16px;padding:12px;border:0;border-radius:8px;background:#2f80ed;color:#fff;font-size:15px;font-weight:600;cursor:pointer;}}
hr{{border:0;border-top:1px solid #2b3646;margin:20px 0;}}
</style></head><body><div class="card">
<h1>Pair Unifideck Device</h1>
<p>Paste a pairing ticket from TrueNAS or another device, or enter a peer's IP and 6-digit PIN.</p>
{banner}
<form method="post" action="/pair/{token}">
  <label for="ticket">Pairing Ticket (doc...)</label>
  <textarea id="ticket" name="ticket" rows="4" placeholder="doc..."></textarea>
  <button type="submit">Pair with Ticket</button>
</form>
<hr>
<form method="post" action="/pair/{token}">
  <label for="host">Or Pair via Host IP + 6-Digit PIN</label>
  <input id="host" name="host" placeholder="172.16.0.149">
  <label for="port">Port</label>
  <input id="port" name="port" type="number" value="9877">
  <label for="pin">6-Digit PIN</label>
  <input id="pin" name="pin" inputmode="numeric" maxlength="6" placeholder="123456">
  <button type="submit">Pair with PIN</button>
</form>
</div></body></html>"#
    )
}

async fn web_pair_get(
    State(st): State<WebPairHttpState>,
    AxumPath(token): AxumPath<String>,
) -> Response {
    if !constant_time_eq(token.as_bytes(), st.token.as_bytes()) {
        return (StatusCode::NOT_FOUND, "Not found").into_response();
    }
    Html(web_pair_html(&st.token, None, false)).into_response()
}

async fn web_pair_post(
    State(st): State<WebPairHttpState>,
    AxumPath(token): AxumPath<String>,
    Form(form): Form<WebPairForm>,
) -> Response {
    if !constant_time_eq(token.as_bytes(), st.token.as_bytes()) {
        return (StatusCode::NOT_FOUND, "Not found").into_response();
    }
    let ticket_opt = form
        .ticket
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty());

    let outcome = if let Some(ticket) = ticket_opt {
        st.node.join_pairing(ticket).await.map(|_| ())
    } else if let (Some(host), Some(pin)) = (
        form.host.as_deref().map(str::trim).filter(|s| !s.is_empty()),
        form.pin.as_deref().map(str::trim).filter(|s| !s.is_empty()),
    ) {
        let port = form.port.unwrap_or(DEFAULT_PAIR_PORT);
        join_via_pin_exchange(&st.node, host, port, pin).await.map(|_| ())
    } else {
        Err(anyhow!("Enter either a pairing ticket or a host + 6-digit PIN"))
    };

    match outcome {
        Ok(()) => {
            *st.web_state.lock().await = None;
            Html(web_pair_html(
                &st.token,
                Some("Device paired! You can close this tab and return to Steam."),
                false,
            ))
            .into_response()
        }
        Err(err) => Html(web_pair_html(
            &st.token,
            Some(&format!("Pairing failed: {err}")),
            true,
        ))
        .into_response(),
    }
}

pub async fn join_via_pin_exchange(
    node: &Arc<IrohNode>,
    host: &str,
    port: u16,
    pin: &str,
) -> Result<String> {
    let url = format!("http://{}:{}/pair/exchange", host.trim(), port);
    let client = reqwest::Client::builder()
        .timeout(Duration::from_secs(10))
        .build()?;
    let resp = client
        .post(&url)
        .json(&serde_json::json!({ "pin": pin.trim() }))
        .send()
        .await
        .with_context(|| format!("connect to pairing peer at {url}"))?;
    let status = resp.status();
    let body: serde_json::Value = resp.json().await.context("parse peer exchange response")?;
    if !status.is_success() || !body.get("ok").and_then(|v| v.as_bool()).unwrap_or(false) {
        let err = body
            .get("error")
            .and_then(|v| v.as_str())
            .unwrap_or("pin_exchange_failed");
        return Err(anyhow!("{err}"));
    }
    let ticket = body
        .get("ticket")
        .and_then(|v| v.as_str())
        .ok_or_else(|| anyhow!("peer response missing ticket"))?;
    node.join_pairing(ticket).await
}

impl PairingManager {
    pub fn new(node: Arc<IrohNode>) -> Arc<Self> {
        Arc::new(Self {
            node,
            pin_state: Arc::new(Mutex::new(None)),
            web_state: Arc::new(Mutex::new(None)),
            beacon_pair_port: Arc::new(RwLock::new(None)),
        })
    }

    /// Spawn UDP LAN discovery responder on `DISCOVERY_PORT` (best-effort).
    pub fn spawn_discovery_responder(self: &Arc<Self>) {
        let mgr = self.clone();
        tokio::spawn(async move {
            let bind_addr = SocketAddr::from((Ipv4Addr::UNSPECIFIED, DISCOVERY_PORT));
            let Ok(sock) = UdpSocket::bind(bind_addr).await else {
                warn!(port = DISCOVERY_PORT, "UDP discovery port busy; responder skipped");
                return;
            };
            let _ = sock.set_broadcast(true);
            let mut buf = [0u8; 1024];
            loop {
                let Ok((len, peer_addr)) = sock.recv_from(&mut buf).await else {
                    continue;
                };
                let Ok(msg) = serde_json::from_slice::<BeaconMessage>(&buf[..len]) else {
                    continue;
                };
                if msg.kind != "discover" {
                    continue;
                }
                let st = mgr.node.status().await;
                if !st.paired {
                    continue;
                }
                let active_port = *mgr.beacon_pair_port.read().await;
                let reply = BeaconMessage {
                    kind: "announce".to_string(),
                    name: host_display_name(),
                    pair_port: active_port.unwrap_or(DEFAULT_PAIR_PORT),
                    mode: st.mode,
                    node_id: st.node_id,
                    pin_active: active_port.is_some(),
                };
                if let Ok(encoded) = serde_json::to_vec(&reply) {
                    let _ = sock.send_to(&encoded, peer_addr).await;
                }
            }
        });
    }

    /// Discover nearby paired peers on the LAN via UDP broadcast.
    pub async fn discover_peers(&self) -> Result<Vec<DiscoveredPeer>> {
        let sock = UdpSocket::bind("0.0.0.0:0").await?;
        sock.set_broadcast(true)?;
        let probe = serde_json::to_vec(&serde_json::json!({ "type": "discover" }))?;
        let target = SocketAddr::from((Ipv4Addr::BROADCAST, DISCOVERY_PORT));
        let _ = sock.send_to(&probe, target).await;

        let self_id = self.node.node_id().to_string();
        let mut peers: HashMap<String, DiscoveredPeer> = HashMap::new();
        let mut buf = [0u8; 2048];
        let deadline = Instant::now() + Duration::from_millis(1200);

        while Instant::now() < deadline {
            let remaining = deadline.saturating_duration_since(Instant::now());
            match tokio::time::timeout(remaining, sock.recv_from(&mut buf)).await {
                Ok(Ok((len, src))) => {
                    if let Ok(msg) = serde_json::from_slice::<BeaconMessage>(&buf[..len]) {
                        if msg.kind == "announce" && !msg.node_id.is_empty() && msg.node_id != self_id {
                            peers.insert(
                                msg.node_id.clone(),
                                DiscoveredPeer {
                                    name: msg.name,
                                    host: src.ip().to_string(),
                                    pair_port: msg.pair_port,
                                    mode: msg.mode,
                                    node_id: msg.node_id,
                                    pin_active: msg.pin_active,
                                },
                            );
                        }
                    }
                }
                _ => break,
            }
        }
        let mut list: Vec<DiscoveredPeer> = peers.into_values().collect();
        list.sort_by(|a, b| b.pin_active.cmp(&a.pin_active).then(a.name.cmp(&b.name)));
        Ok(list)
    }

    /// Open a PIN pairing listener (permanent on seed when `ttl = None`, 3-min on daemon).
    pub async fn open_pin_pairing(
        self: &Arc<Self>,
        fixed_pin: Option<String>,
        preferred_port: u16,
        ttl: Option<Duration>,
    ) -> Result<PinSessionInfo> {
        self.close_pin_pairing().await;

        let pin = match fixed_pin {
            Some(p) => p,
            None => generate_pin()?,
        };
        let listener = match TcpListener::bind(SocketAddr::from((Ipv4Addr::UNSPECIFIED, preferred_port))).await {
            Ok(l) => l,
            Err(_) => TcpListener::bind(SocketAddr::from((Ipv4Addr::UNSPECIFIED, 0))).await?,
        };
        let bound_port = listener.local_addr()?.port();
        let expires_at = ttl.map(|d| Instant::now() + d);

        let http_state = PinHttpState {
            node: self.node.clone(),
            pin_state: self.pin_state.clone(),
        };
        let app = Router::new()
            .route("/pair/exchange", post(handle_pin_exchange))
            .with_state(http_state);

        let beacon_port_ref = self.beacon_pair_port.clone();
        let pin_state_ref = self.pin_state.clone();
        let task = tokio::spawn(async move {
            let server = axum::serve(listener, app);
            if let Some(dur) = ttl {
                let _ = tokio::time::timeout(dur, server).await;
                *beacon_port_ref.write().await = None;
                *pin_state_ref.lock().await = None;
            } else {
                let _ = server.await;
            }
        });

        *self.beacon_pair_port.write().await = Some(bound_port);
        *self.pin_state.lock().await = Some(ActivePinState {
            pin: pin.clone(),
            expires_at,
            failed_attempts: 0,
            window_start: Instant::now(),
            task: Some(task),
        });

        info!(port = bound_port, "PIN pairing listener opened");
        Ok(PinSessionInfo {
            active: true,
            pin,
            port: bound_port,
            hosts: detect_lan_ipv4(),
            expires_in_s: ttl.map(|d| d.as_secs()).unwrap_or(0),
        })
    }

    pub async fn close_pin_pairing(&self) {
        *self.beacon_pair_port.write().await = None;
        if let Some(mut st) = self.pin_state.lock().await.take() {
            if let Some(handle) = st.task.take() {
                handle.abort();
            }
        }
    }

    /// Open a 3-minute local web page + QR code so the user can pair from phone/PC.
    pub async fn open_web_pairing(self: &Arc<Self>, ttl: Duration) -> Result<WebPairInfo> {
        self.close_web_pairing().await;

        let token = generate_token()?;
        let listener = TcpListener::bind(SocketAddr::from((Ipv4Addr::UNSPECIFIED, 0))).await?;
        let bound_port = listener.local_addr()?.port();
        let lan_ip = detect_lan_ipv4()
            .into_iter()
            .next()
            .unwrap_or_else(|| "127.0.0.1".to_string());
        let url = format!("http://{lan_ip}:{bound_port}/pair/{token}");
        let qr_svg = render_qr_svg(&url)?;

        let http_state = WebPairHttpState {
            node: self.node.clone(),
            token: token.clone(),
            web_state: self.web_state.clone(),
        };
        let app = Router::new()
            .route("/pair/{token}", get(web_pair_get).post(web_pair_post))
            .with_state(http_state);

        let web_state_ref = self.web_state.clone();
        let task = tokio::spawn(async move {
            let _ = tokio::time::timeout(ttl, axum::serve(listener, app)).await;
            *web_state_ref.lock().await = None;
        });

        *self.web_state.lock().await = Some(ActiveWebState { task: Some(task) });

        info!(port = bound_port, "web companion pairing listener opened");
        Ok(WebPairInfo {
            active: true,
            url,
            qr_svg,
            expires_in_s: ttl.as_secs(),
        })
    }

    pub async fn close_web_pairing(&self) {
        if let Some(mut st) = self.web_state.lock().await.take() {
            if let Some(handle) = st.task.take() {
                handle.abort();
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use iroh::RelayMode;

    #[test]
    fn pin_generation_and_qr_svg() {
        let pin = generate_pin().unwrap();
        assert_eq!(pin.len(), 6);
        assert!(pin.chars().all(|c| c.is_ascii_digit()));
        assert!(constant_time_eq(b"123456", b"123456"));
        assert!(!constant_time_eq(b"123456", b"123457"));

        let svg = render_qr_svg("http://10.10.1.98:9877/pair/abc").unwrap();
        assert!(svg.contains("<svg"));
        assert!(svg.contains("</svg>"));
    }

    #[tokio::test(flavor = "multi_thread", worker_threads = 2)]
    async fn pin_exchange_rejects_wrong_pin_and_pairs_on_valid_pin() -> Result<()> {
        let host_dir = tempfile::tempdir()?;
        let client_dir = tempfile::tempdir()?;

        let host = IrohNode::start_with_relay(
            host_dir.path().to_path_buf(),
            true,
            0,
            RelayMode::Disabled,
        )
        .await?;
        let (_doc_id, _ticket) = host.ensure_seed_doc(None).await?;
        let mgr = PairingManager::new(host.clone());
        let info = mgr
            .open_pin_pairing(Some("246810".to_string()), 0, Some(Duration::from_secs(30)))
            .await?;

        let client = IrohNode::start_with_relay(
            client_dir.path().to_path_buf(),
            false,
            0,
            RelayMode::Disabled,
        )
        .await?;

        // Wrong PIN rejected
        let bad = join_via_pin_exchange(&client, "127.0.0.1", info.port, "000000").await;
        assert!(bad.is_err());

        // Valid PIN exchanges ticket & joins doc
        let joined_doc = join_via_pin_exchange(&client, "127.0.0.1", info.port, "246810").await?;
        assert!(!joined_doc.is_empty());
        assert!(client.status().await.paired);

        mgr.close_pin_pairing().await;
        client.shutdown().await;
        host.shutdown().await;
        Ok(())
    }
}
