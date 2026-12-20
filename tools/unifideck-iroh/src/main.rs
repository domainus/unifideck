//! `unifideck-iroh` — P2P game save sync daemon (SteamOS/Linux) and headless seed server (TrueNAS).

mod archive;
mod http_api;
mod node;
mod pairing;

use std::fs;
use std::net::SocketAddr;
use std::path::PathBuf;
use std::sync::Arc;
use std::time::Duration;

use anyhow::{Context, Result};
use clap::{Parser, Subcommand};
use tokio::net::{TcpListener, UnixListener};
use tracing::{info, warn};
use tracing_subscriber::EnvFilter;

use crate::http_api::{build_health_router, build_router};
use crate::node::IrohNode;
use crate::pairing::{load_or_create_seed_pin, PairingManager, DEFAULT_PAIR_PORT};

#[derive(Parser, Debug)]
#[command(name = "unifideck-iroh", version, about)]
struct Cli {
    #[command(subcommand)]
    command: Command,
}

#[derive(Subcommand, Debug)]
enum Command {
    /// Run local daemon on a SteamOS / Linux gaming device (serves Unix socket API).
    Daemon {
        /// Persistent data directory for iroh keys, docs, and blob cache.
        #[arg(long, env = "UNIFIDECK_IROH_DATA_DIR")]
        data_dir: PathBuf,
        /// Unix domain socket path for Unifideck plugin & launcher RPC.
        #[arg(long, env = "UNIFIDECK_IROH_SOCKET")]
        socket: PathBuf,
        /// Optional fixed UDP port for iroh QUIC (0 = OS-assigned).
        #[arg(long, default_value_t = 0, env = "UNIFIDECK_IROH_PORT")]
        port: u16,
    },
    /// Run headless 24/7 seed server (e.g. on TrueNAS / Docker) that keeps all save blobs pinned.
    Seed {
        /// Persistent data directory for keys, docs, blobs, and pairing-ticket.txt.
        #[arg(long, env = "UNIFIDECK_IROH_DATA_DIR", default_value = "/data")]
        data_dir: PathBuf,
        /// Optional existing pairing ticket to join instead of creating a new namespace.
        #[arg(long, env = "UNIFIDECK_IROH_JOIN_TICKET")]
        join: Option<String>,
        /// Optional fixed UDP port for iroh QUIC (recommended on TrueNAS / Docker).
        #[arg(long, default_value_t = 11204, env = "UNIFIDECK_IROH_PORT")]
        port: u16,
        /// Localhost-only health/status HTTP port for Docker HEALTHCHECK (0 = disabled).
        #[arg(long, default_value_t = 9876, env = "UNIFIDECK_IROH_HEALTH_PORT")]
        health_port: u16,
        /// TCP port for 6-digit PIN pairing handoff (0 = disabled).
        #[arg(long, default_value_t = DEFAULT_PAIR_PORT, env = "UNIFIDECK_IROH_PAIR_PORT")]
        pair_port: u16,
        /// Optional fixed 6-digit pairing PIN (otherwise persisted at <data_dir>/pairing-pin.txt).
        #[arg(long, env = "UNIFIDECK_IROH_PAIR_PIN")]
        pair_pin: Option<String>,
    },
}

fn spawn_periodic_sync(node: Arc<IrohNode>) {
    tokio::spawn(async move {
        // iroh-docs already maintains live gossip subscriptions after initial
        // join/restore. Re-triggering DirectJoin every 30s from both peers
        // causes redundant concurrent stream closes; a 5-minute fallback tick
        // recovers cleanly from sleep/wake or network changes without noise.
        let mut interval = tokio::time::interval(Duration::from_secs(300));
        // Skip immediate tick on cold boot (restore_saved_doc already syncs).
        interval.tick().await;
        loop {
            interval.tick().await;
            node.trigger_sync().await;
        }
    });
}

fn spawn_periodic_gc(node: Arc<IrohNode>) {
    tokio::spawn(async move {
        let mut interval = tokio::time::interval(Duration::from_secs(6 * 3600));
        // Skip immediate tick on cold boot.
        interval.tick().await;
        loop {
            interval.tick().await;
            if let Err(err) = node.run_gc().await {
                warn!(error = %err, "periodic iroh GC failed");
            }
        }
    });
}

async fn shutdown_signal() {
    let ctrl_c = async {
        let _ = tokio::signal::ctrl_c().await;
    };
    #[cfg(unix)]
    let terminate = async {
        if let Ok(mut sig) =
            tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())
        {
            sig.recv().await;
        }
    };
    #[cfg(not(unix))]
    let terminate = std::future::pending::<()>();

    tokio::select! {
        _ = ctrl_c => {},
        _ = terminate => {},
    }
}

async fn run_daemon(data_dir: PathBuf, socket: PathBuf, port: u16) -> Result<()> {
    let node = IrohNode::start(data_dir, false, port).await?;
    let pairing = PairingManager::new(node.clone());
    pairing.spawn_discovery_responder();
    spawn_periodic_sync(node.clone());
    spawn_periodic_gc(node.clone());

    if let Some(parent) = socket.parent() {
        fs::create_dir_all(parent)?;
    }
    if socket.exists() {
        let _ = fs::remove_file(&socket);
    }
    let listener = UnixListener::bind(&socket)
        .with_context(|| format!("bind unix socket {}", socket.display()))?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(&socket, fs::Permissions::from_mode(0o600));
    }

    info!(socket = %socket.display(), "listening on unix socket");
    let app = build_router(node.clone(), pairing.clone());
    axum::serve(listener, app)
        .with_graceful_shutdown(shutdown_signal())
        .await
        .context("unix socket server error")?;

    pairing.close_pin_pairing().await;
    pairing.close_web_pairing().await;
    let _ = fs::remove_file(&socket);
    node.shutdown().await;
    Ok(())
}

async fn run_seed(
    data_dir: PathBuf,
    join: Option<String>,
    port: u16,
    health_port: u16,
    pair_port: u16,
    pair_pin: Option<String>,
) -> Result<()> {
    let node = IrohNode::start(data_dir.clone(), true, port).await?;
    let (doc_id, ticket) = node.ensure_seed_doc(join.as_deref()).await?;

    let ticket_file = data_dir.join("pairing-ticket.txt");
    fs::write(&ticket_file, format!("{ticket}\n"))?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(&ticket_file, fs::Permissions::from_mode(0o600));
    }

    let pairing = PairingManager::new(node.clone());
    pairing.spawn_discovery_responder();
    if pair_port > 0 {
        let pin = load_or_create_seed_pin(&data_dir, pair_pin.as_deref())?;
        pairing
            .open_pin_pairing(Some(pin), pair_port, None)
            .await
            .context("open seed PIN pairing listener")?;
        info!(
            pair_port,
            pin_file = %data_dir.join("pairing-pin.txt").display(),
            "seed 6-digit PIN pairing enabled"
        );
    }

    info!(
        doc_id = %doc_id,
        ticket_file = %ticket_file.display(),
        "seed node ready (pairing ticket written with mode 0600)"
    );
    spawn_periodic_sync(node.clone());
    spawn_periodic_gc(node.clone());

    if health_port > 0 {
        let addr: SocketAddr = ([127, 0, 0, 1], health_port).into();
        let listener = TcpListener::bind(addr)
            .await
            .with_context(|| format!("bind health port {addr}"))?;
        info!(%addr, "seed health endpoint listening");
        let app = build_health_router(node.clone(), pairing.clone());
        axum::serve(listener, app)
            .with_graceful_shutdown(shutdown_signal())
            .await
            .context("seed health server error")?;
    } else {
        shutdown_signal().await;
    }

    warn!("shutting down seed node");
    pairing.close_pin_pairing().await;
    node.shutdown().await;
    Ok(())
}

#[tokio::main]
async fn main() -> Result<()> {
    let filter = EnvFilter::try_from_default_env().unwrap_or_else(|_| EnvFilter::new("info"));
    tracing_subscriber::fmt().with_env_filter(filter).init();

    let cli = Cli::parse();
    match cli.command {
        Command::Daemon {
            data_dir,
            socket,
            port,
        } => run_daemon(data_dir, socket, port).await,
        Command::Seed {
            data_dir,
            join,
            port,
            health_port,
            pair_port,
            pair_pin,
        } => run_seed(data_dir, join, port, health_port, pair_port, pair_pin).await,
    }
}
