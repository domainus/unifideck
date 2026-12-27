//! Persistent iroh endpoint + blobs + gossip + docs manager for save sync.

use std::collections::HashSet;
use std::fs;
use std::io::Read;
use std::net::{Ipv4Addr, SocketAddrV4};
use std::path::{Path, PathBuf};
use std::str::FromStr;
use std::sync::Arc;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use anyhow::{anyhow, Context, Result};
use bytes::Bytes;
use futures_lite::StreamExt;
use iroh::address_lookup::memory::MemoryLookup;
use iroh::dns::{DnsResolver, FallbackMode};
use iroh::endpoint::presets;
use iroh::protocol::Router;
use iroh::{Endpoint, EndpointAddr, EndpointId, RelayMode, SecretKey};
use iroh_blobs::api::Store as BlobsStore;
use iroh_blobs::store::fs::FsStore;
use iroh_blobs::{BlobsProtocol, Hash};
use iroh_docs::api::protocol::{AddrInfoOptions, ShareMode};
use iroh_docs::api::{Doc, DocsApi};
use iroh_docs::protocol::Docs;
use iroh_docs::store::{DownloadPolicy, FilterKind, Query};
use iroh_docs::{AuthorId, DocTicket, NamespaceId};
use iroh_gossip::net::Gossip;
use serde::{Deserialize, Serialize};
use tokio::sync::{Mutex, RwLock};
use tracing::{info, warn};

use crate::archive::{pack_save_dir, unpack_save_archive};

const META_PREFIX: &str = "meta/";
const BLOB_PREFIX: &str = "blob/";
const HIST_PREFIX: &str = "hist/";
const HBLOB_PREFIX: &str = "hblob/";
const DEFAULT_HISTORY_LIMIT: usize = 10;

/// Race public fallback resolvers (including DoH) alongside system DNS so a
/// blackholed or VPN-restricted `/etc/resolv.conf` nameserver cannot stall
/// discovery past iroh's 3s per-lookup timeout.
const DNS_FALLBACK_MODE: FallbackMode = FallbackMode::Eager;

pub(crate) fn build_dns_resolver() -> DnsResolver {
    DnsResolver::builder()
        .with_system_defaults()
        .with_fallback_mode(DNS_FALLBACK_MODE)
        .build()
}

fn history_limit() -> usize {
    std::env::var("UNIFIDECK_IROH_HISTORY_LIMIT")
        .ok()
        .and_then(|v| v.parse::<usize>().ok())
        .map(|n| n.clamp(1, 50))
        .unwrap_or(DEFAULT_HISTORY_LIMIT)
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct PairState {
    pub doc_id: Option<String>,
    pub ticket: Option<String>,
    pub known_peers: Vec<EndpointAddr>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SaveManifest {
    pub version: u32,
    pub store: String,
    pub game_id: String,
    pub device_id: String,
    pub updated_at: f64,
    pub file_count: usize,
    pub total_bytes: u64,
    pub archive_hash: String,
    pub archive_size: u64,
    pub content_sha256: String,
}

#[derive(Debug, Clone, Serialize)]
pub struct NodeStatus {
    pub running: bool,
    pub mode: String,
    pub node_id: String,
    pub paired: bool,
    pub doc_id: Option<String>,
    pub ticket: Option<String>,
    pub peers_connected: usize,
    pub peer_ids: Vec<String>,
    pub saved_games_count: usize,
}

#[derive(Debug, Clone, Serialize)]
pub struct SaveInfoResponse {
    pub has_saves: bool,
    pub timestamp: f64,
    pub file_count: usize,
    pub total_bytes: u64,
    pub device_id: Option<String>,
    pub archive_hash: Option<String>,
    pub content_sha256: Option<String>,
}

#[derive(Debug, Clone, Serialize)]
pub struct PushResponse {
    pub ok: bool,
    pub manifest: SaveManifest,
}

#[derive(Debug, Clone, Serialize)]
pub struct PullResponse {
    pub ok: bool,
    pub extracted_files: usize,
    pub manifest: Option<SaveManifest>,
}

#[derive(Debug, Clone, Serialize)]
pub struct GameMetric {
    pub store: String,
    pub game_id: String,
    pub device_id: String,
    pub updated_at: f64,
    pub file_count: usize,
    pub total_bytes: u64,
    pub archive_size: u64,
    pub snapshot_count: usize,
}

#[derive(Debug, Clone, Serialize)]
pub struct NodeMetrics {
    pub ok: bool,
    pub mode: String,
    pub node_id: String,
    pub version: String,
    pub uptime_seconds: u64,
    pub paired: bool,
    pub doc_id: Option<String>,
    pub peers_connected: usize,
    pub saved_games_count: usize,
    pub total_history_snapshots: usize,
    pub total_save_bytes: u64,
    pub total_archive_bytes: u64,
    pub history_limit: usize,
    pub last_gc_epoch: Option<f64>,
    pub games: Vec<GameMetric>,
}

#[derive(Debug, Clone, Serialize)]
pub struct GcReport {
    pub ok: bool,
    pub pruned_history_keys: usize,
    pub pruned_tags: usize,
    pub retained_games: usize,
}

pub struct IrohNode {
    data_dir: PathBuf,
    is_seed: bool,
    started_at: Instant,
    endpoint: Endpoint,
    address_lookup: MemoryLookup,
    router: Router,
    blobs: BlobsStore,
    docs: DocsApi,
    author: AuthorId,
    state: RwLock<PairState>,
    active_doc: RwLock<Option<Doc>>,
    last_sync_at: Mutex<Option<Instant>>,
    last_gc_epoch: RwLock<Option<f64>>,
}

fn now_epoch_f64() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

fn load_or_create_secret_key(path: &Path) -> Result<SecretKey> {
    if path.is_file() {
        let raw = fs::read(path).with_context(|| format!("read {}", path.display()))?;
        if raw.len() == 32 {
            let mut arr = [0u8; 32];
            arr.copy_from_slice(&raw);
            return Ok(SecretKey::from_bytes(&arr));
        }
    }
    let mut bytes = [0u8; 32];
    let mut urandom = fs::File::open("/dev/urandom").context("open /dev/urandom")?;
    urandom.read_exact(&mut bytes).context("read /dev/urandom")?;
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)?;
    }
    fs::write(path, bytes)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(path, fs::Permissions::from_mode(0o600));
    }
    Ok(SecretKey::from_bytes(&bytes))
}

fn state_path(data_dir: &Path) -> PathBuf {
    data_dir.join("pair_state.json")
}

fn load_pair_state(data_dir: &Path) -> PairState {
    let p = state_path(data_dir);
    if !p.is_file() {
        return PairState::default();
    }
    fs::read_to_string(&p)
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default()
}

fn save_pair_state(data_dir: &Path, state: &PairState) -> Result<()> {
    let p = state_path(data_dir);
    let tmp = p.with_extension("json.tmp");
    let json = serde_json::to_string_pretty(state)?;
    fs::write(&tmp, json)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(&tmp, fs::Permissions::from_mode(0o600));
    }
    fs::rename(&tmp, &p)?;
    Ok(())
}

impl IrohNode {
    pub async fn start(data_dir: PathBuf, is_seed: bool, bind_port: u16) -> Result<Arc<Self>> {
        Self::start_with_relay(data_dir, is_seed, bind_port, RelayMode::Default).await
    }

    pub async fn start_with_relay(
        data_dir: PathBuf,
        is_seed: bool,
        bind_port: u16,
        relay_mode: RelayMode,
    ) -> Result<Arc<Self>> {
        fs::create_dir_all(data_dir.join("blobs"))?;
        fs::create_dir_all(data_dir.join("docs"))?;
        let secret_key = load_or_create_secret_key(&data_dir.join("node.key"))?;

        let address_lookup = MemoryLookup::new();
        let ep_builder = if matches!(relay_mode, RelayMode::Disabled) {
            Endpoint::builder(presets::Minimal)
                .secret_key(secret_key)
                .relay_mode(RelayMode::Disabled)
                .address_lookup(address_lookup.clone())
                .bind_addr(SocketAddrV4::new(Ipv4Addr::LOCALHOST, bind_port))
                .context("configure localhost bind_addr")?
        } else {
            let b = Endpoint::builder(presets::N0)
                .secret_key(secret_key)
                .relay_mode(relay_mode)
                .dns_resolver(build_dns_resolver())
                .address_lookup(address_lookup.clone());
            if bind_port > 0 {
                b.bind_addr(SocketAddrV4::new(Ipv4Addr::UNSPECIFIED, bind_port))
                    .context("configure bind_addr")?
            } else {
                b
            }
        };
        let endpoint = ep_builder.bind().await.context("bind iroh endpoint")?;

        let blobs_fs = FsStore::load(data_dir.join("blobs"))
            .await
            .context("load iroh-blobs FsStore")?;
        let blobs: BlobsStore = blobs_fs.into();
        let gossip = Gossip::builder().spawn(endpoint.clone());
        let docs = Docs::persistent(data_dir.join("docs"))
            .spawn(endpoint.clone(), blobs.clone(), gossip.clone())
            .await
            .context("spawn iroh-docs")?;

        let router = Router::builder(endpoint.clone())
            .accept(iroh_blobs::ALPN, BlobsProtocol::new(&blobs, None))
            .accept(iroh_docs::ALPN, docs.clone())
            .accept(iroh_gossip::ALPN, gossip.clone())
            .spawn();

        let docs_api = docs.api().clone();
        let author = docs_api.author_default().await.context("default author")?;
        let saved_state = load_pair_state(&data_dir);
        for addr in &saved_state.known_peers {
            address_lookup.add_endpoint_info(addr.clone());
        }

        let node = Arc::new(Self {
            data_dir,
            is_seed,
            started_at: Instant::now(),
            endpoint,
            address_lookup,
            router,
            blobs,
            docs: docs_api,
            author,
            state: RwLock::new(saved_state),
            active_doc: RwLock::new(None),
            last_sync_at: Mutex::new(None),
            last_gc_epoch: RwLock::new(None),
        });

        node.restore_saved_doc().await?;
        info!(
            node_id = %node.endpoint.id(),
            mode = if is_seed { "seed" } else { "daemon" },
            "unifideck-iroh node started"
        );
        Ok(node)
    }

    pub fn node_id(&self) -> EndpointId {
        self.endpoint.id()
    }

    async fn apply_download_policy(&self, doc: &Doc) -> Result<()> {
        let policy = if self.is_seed {
            // Seed server retains every manifest, history entry, and save archive blob 24/7.
            DownloadPolicy::EverythingExcept(vec![])
        } else {
            // Handhelds auto-sync tiny meta/* + hist/* manifests; save blobs pull on demand.
            DownloadPolicy::NothingExcept(vec![
                FilterKind::Prefix(Bytes::from_static(META_PREFIX.as_bytes())),
                FilterKind::Prefix(Bytes::from_static(HIST_PREFIX.as_bytes())),
            ])
        };
        doc.set_download_policy(policy).await?;
        Ok(())
    }

    async fn restore_saved_doc(&self) -> Result<()> {
        let (doc_id_opt, peers) = {
            let st = self.state.read().await;
            (st.doc_id.clone(), st.known_peers.clone())
        };
        if let Some(doc_id_str) = doc_id_opt {
            if let Ok(ns) = NamespaceId::from_str(&doc_id_str) {
                if let Some(doc) = self.docs.open(ns).await? {
                    self.apply_download_policy(&doc).await?;
                    if !peers.is_empty() {
                        let _ = doc.start_sync(peers).await;
                    }
                    *self.active_doc.write().await = Some(doc);
                    info!(doc_id = %doc_id_str, "restored persisted save-sync document");
                }
            }
        }
        Ok(())
    }

    pub async fn create_pairing(&self) -> Result<(String, String)> {
        let _ = tokio::time::timeout(Duration::from_secs(2), self.endpoint.online()).await;
        let doc = self.docs.create().await.context("create doc")?;
        self.apply_download_policy(&doc).await?;
        let ticket = doc
            .share(ShareMode::Write, AddrInfoOptions::RelayAndAddresses)
            .await
            .context("share doc ticket")?;
        let doc_id = doc.id().to_string();
        let ticket_str = ticket.to_string();

        {
            let mut st = self.state.write().await;
            st.doc_id = Some(doc_id.clone());
            st.ticket = Some(ticket_str.clone());
            save_pair_state(&self.data_dir, &st)?;
        }
        *self.active_doc.write().await = Some(doc);
        Ok((doc_id, ticket_str))
    }

    pub async fn join_pairing(&self, ticket_str: &str) -> Result<String> {
        let ticket = DocTicket::from_str(ticket_str.trim())
            .map_err(|e| anyhow!("invalid pairing ticket: {e}"))?;
        let ticket_nodes = ticket.nodes.clone();
        for addr in &ticket_nodes {
            self.address_lookup.add_endpoint_info(addr.clone());
        }
        let doc = self.docs.import(ticket).await.context("import doc ticket")?;
        self.apply_download_policy(&doc).await?;
        let doc_id = doc.id().to_string();

        // Generate a refreshed share ticket including this node as well, or store original.
        {
            let mut st = self.state.write().await;
            st.doc_id = Some(doc_id.clone());
            st.ticket = Some(ticket_str.trim().to_string());
            for addr in &ticket_nodes {
                if addr.id != self.endpoint.id()
                    && !st.known_peers.iter().any(|existing| existing.id == addr.id)
                {
                    st.known_peers.push(addr.clone());
                }
            }
            save_pair_state(&self.data_dir, &st)?;
        }
        if !ticket_nodes.is_empty() {
            let _ = doc.start_sync(ticket_nodes).await;
        }
        *self.active_doc.write().await = Some(doc);
        Ok(doc_id)
    }

    pub async fn leave_pairing(&self) -> Result<()> {
        let prev = self.active_doc.write().await.take();
        if let Some(doc) = prev {
            let id = doc.id();
            let _ = doc.leave().await;
            let _ = doc.close().await;
            let _ = self.docs.drop_doc(id).await;
        }
        let mut st = self.state.write().await;
        *st = PairState::default();
        save_pair_state(&self.data_dir, &st)?;
        Ok(())
    }

    pub async fn ensure_seed_doc(&self, join_ticket: Option<&str>) -> Result<(String, String)> {
        if let Some(ticket) = join_ticket {
            let doc_id = self.join_pairing(ticket).await?;
            return Ok((doc_id, ticket.to_string()));
        }
        if let Some(doc) = self.active_doc.read().await.as_ref() {
            let _ = tokio::time::timeout(Duration::from_secs(5), self.endpoint.online()).await;
            // Refresh ticket so it reflects current relay/addresses on restart.
            let ticket = doc
                .share(ShareMode::Write, AddrInfoOptions::RelayAndAddresses)
                .await?;
            let ticket_str = ticket.to_string();
            let doc_id = doc.id().to_string();
            let mut st = self.state.write().await;
            st.ticket = Some(ticket_str.clone());
            save_pair_state(&self.data_dir, &st)?;
            return Ok((doc_id, ticket_str));
        }
        self.create_pairing().await
    }

    async fn collect_peer_ids(&self, doc: &Doc) -> Vec<EndpointId> {
        let mut seen = HashSet::new();
        let mut out = Vec::new();
        let self_id = self.endpoint.id();

        if let Ok(Some(sync_peers)) = doc.get_sync_peers().await {
            for raw in sync_peers {
                if let Ok(id) = EndpointId::from_bytes(&raw) {
                    if id != self_id && seen.insert(id) {
                        out.push(id);
                    }
                }
            }
        }
        let st = self.state.read().await;
        for addr in &st.known_peers {
            if addr.id != self_id && seen.insert(addr.id) {
                out.push(addr.id);
            }
        }
        out
    }

    pub async fn trigger_sync(&self) {
        let doc = match self.active_doc.read().await.clone() {
            Some(d) => d,
            None => return,
        };
        let peers = self.state.read().await.known_peers.clone();
        if !peers.is_empty() {
            if let Err(err) = doc.start_sync(peers).await {
                warn!(error = %err, "background doc sync failed");
            }
        }
    }

    pub async fn status(&self) -> NodeStatus {
        let st = self.state.read().await.clone();
        let doc_opt = self.active_doc.read().await.clone();
        let mut peer_ids = Vec::new();
        let mut saved_games_count = 0usize;

        if let Some(ref doc) = doc_opt {
            peer_ids = self
                .collect_peer_ids(doc)
                .await
                .into_iter()
                .map(|id| id.to_string())
                .collect();
            if let Ok(stream) = doc.get_many(Query::key_prefix(META_PREFIX)).await {
                tokio::pin!(stream);
                let mut keys = HashSet::new();
                while let Some(Ok(entry)) = stream.next().await {
                    keys.insert(entry.key().to_vec());
                }
                saved_games_count = keys.len();
            }
        }

        NodeStatus {
            running: true,
            mode: if self.is_seed { "seed" } else { "daemon" }.to_string(),
            node_id: self.endpoint.id().to_string(),
            paired: doc_opt.is_some(),
            doc_id: st.doc_id,
            ticket: st.ticket,
            peers_connected: peer_ids.len(),
            peer_ids,
            saved_games_count,
        }
    }

    async fn read_blob_bytes(&self, hash: Hash, peers: &[EndpointId]) -> Result<Bytes> {
        if !self.blobs.blobs().has(hash).await.unwrap_or(false) {
            if peers.is_empty() {
                return Err(anyhow!("blob {hash} not present locally and no peers available"));
            }
            let downloader = self.blobs.downloader(&self.endpoint);
            tokio::time::timeout(
                Duration::from_secs(20),
                downloader.download(hash, peers.to_vec()),
            )
            .await
            .map_err(|_| anyhow!("timed out downloading blob {hash} from peers"))?
            .with_context(|| format!("download blob {hash} from {} peer(s)", peers.len()))?;
        }
        let data = self
            .blobs
            .blobs()
            .get_bytes(hash)
            .await
            .with_context(|| format!("read blob {hash}"))?;
        Ok(data)
    }

    async fn latest_manifest(&self, store: &str, game_id: &str) -> Result<Option<SaveManifest>> {
        let doc = self
            .active_doc
            .read()
            .await
            .clone()
            .ok_or_else(|| anyhow!("iroh sync is not paired"))?;
        let key = format!("{META_PREFIX}{store}/{game_id}");
        let peers = self.collect_peer_ids(&doc).await;

        let stream = doc.get_many(Query::key_exact(key)).await?;
        tokio::pin!(stream);
        let mut best: Option<SaveManifest> = None;

        while let Some(entry_res) = stream.next().await {
            let entry = match entry_res {
                Ok(e) => e,
                Err(_) => continue,
            };
            if entry.content_len() == 0 {
                continue;
            }
            let bytes = match self.read_blob_bytes(entry.content_hash(), &peers).await {
                Ok(b) => b,
                Err(err) => {
                    warn!(error = %err, "could not fetch manifest blob");
                    continue;
                }
            };
            if let Ok(manifest) = serde_json::from_slice::<SaveManifest>(&bytes) {
                let replace = best
                    .as_ref()
                    .map(|cur| manifest.updated_at > cur.updated_at)
                    .unwrap_or(true);
                if replace {
                    best = Some(manifest);
                }
            }
        }
        Ok(best)
    }

    async fn sync_if_stale(&self, min_interval: Duration) {
        let should_sync = {
            let mut guard = self.last_sync_at.lock().await;
            let stale = guard
                .map(|t| t.elapsed() >= min_interval)
                .unwrap_or(true);
            if stale {
                *guard = Some(Instant::now());
            }
            stale
        };
        if should_sync {
            self.trigger_sync().await;
            tokio::time::sleep(Duration::from_millis(250)).await;
        }
    }

    pub async fn get_save_info(&self, store: &str, game_id: &str) -> Result<SaveInfoResponse> {
        self.sync_if_stale(Duration::from_secs(3)).await;
        match self.latest_manifest(store, game_id).await? {
            Some(m) => Ok(SaveInfoResponse {
                has_saves: true,
                timestamp: m.updated_at,
                file_count: m.file_count,
                total_bytes: m.total_bytes,
                device_id: Some(m.device_id),
                archive_hash: Some(m.archive_hash),
                content_sha256: Some(m.content_sha256),
            }),
            None => Ok(SaveInfoResponse {
                has_saves: false,
                timestamp: 0.0,
                file_count: 0,
                total_bytes: 0,
                device_id: None,
                archive_hash: None,
                content_sha256: None,
            }),
        }
    }

    pub async fn push_save(
        &self,
        store: &str,
        game_id: &str,
        local_dir: &Path,
        device_id: &str,
        include_globs: &[String],
    ) -> Result<PushResponse> {
        let doc = self
            .active_doc
            .read()
            .await
            .clone()
            .ok_or_else(|| anyhow!("iroh sync is not paired"))?;

        let dir_owned = local_dir.to_path_buf();
        let globs_owned = include_globs.to_vec();
        let packed = tokio::task::spawn_blocking(move || pack_save_dir(&dir_owned, &globs_owned))
            .await
            .context("pack task join")??;

        let archive_size = packed.bytes.len() as u64;
        let tag_name = format!("save:{store}:{game_id}");
        let added = self
            .blobs
            .blobs()
            .add_bytes(packed.bytes)
            .with_named_tag(tag_name.as_bytes())
            .await
            .context("store archive blob")?;
        let archive_hash = added.hash;

        let updated_at = now_epoch_f64();
        let ts_ms = (updated_at * 1000.0).max(0.0) as u64;
        let manifest = SaveManifest {
            version: 1,
            store: store.to_string(),
            game_id: game_id.to_string(),
            device_id: device_id.to_string(),
            updated_at,
            file_count: packed.file_count,
            total_bytes: packed.total_bytes,
            archive_hash: archive_hash.to_string(),
            archive_size,
            content_sha256: packed.content_sha256,
        };

        // Pin a versioned history tag so rollback snapshots survive subsequent pushes.
        let hist_tag = format!("save-hist:{store}:{game_id}:{ts_ms:016}");
        let _ = self
            .blobs
            .tags()
            .set(hist_tag.as_bytes(), iroh_blobs::HashAndFormat::raw(archive_hash))
            .await;

        // Record the archive blob hash in the doc so seed nodes auto-download it.
        let blob_key = format!("{BLOB_PREFIX}{store}/{game_id}");
        doc.set_hash(self.author, blob_key, archive_hash, archive_size)
            .await
            .context("doc set_hash for archive")?;

        let meta_key = format!("{META_PREFIX}{store}/{game_id}");
        let meta_bytes = serde_json::to_vec(&manifest)?;
        doc.set_bytes(self.author, meta_key, meta_bytes.clone())
            .await
            .context("doc set_bytes for manifest")?;

        // Append snapshot into the per-game ring buffer (hist/* + hblob/*).
        let hist_key = format!("{HIST_PREFIX}{store}/{game_id}/{ts_ms:016}");
        let hblob_key = format!("{HBLOB_PREFIX}{store}/{game_id}/{ts_ms:016}");
        let _ = doc
            .set_hash(self.author, hblob_key, archive_hash, archive_size)
            .await;
        let _ = doc.set_bytes(self.author, hist_key, meta_bytes).await;
        let _ = self.prune_game_history(&doc, store, game_id, history_limit()).await;

        self.trigger_sync().await;
        // Brief grace window so gossip/sync reaches connected LAN/seed peers before return.
        tokio::time::sleep(Duration::from_millis(400)).await;

        info!(
            store = %store,
            game_id = %game_id,
            files = manifest.file_count,
            bytes = manifest.total_bytes,
            "pushed save archive to iroh"
        );
        Ok(PushResponse { ok: true, manifest })
    }

    async fn prune_game_history(
        &self,
        doc: &Doc,
        store: &str,
        game_id: &str,
        limit: usize,
    ) -> Result<usize> {
        let prefix = format!("{HIST_PREFIX}{store}/{game_id}/");
        let stream = doc.get_many(Query::key_prefix(prefix.clone())).await?;
        tokio::pin!(stream);
        let mut keys: Vec<String> = Vec::new();
        let mut seen = HashSet::new();
        while let Some(Ok(entry)) = stream.next().await {
            if entry.content_len() == 0 {
                continue;
            }
            if let Ok(k) = std::str::from_utf8(entry.key()) {
                if seen.insert(k.to_string()) {
                    keys.push(k.to_string());
                }
            }
        }
        if keys.len() <= limit {
            return Ok(0);
        }
        keys.sort();
        let drop_count = keys.len() - limit;
        let mut pruned = 0usize;
        for old_hist_key in keys.into_iter().take(drop_count) {
            let suffix = old_hist_key.strip_prefix(&prefix).unwrap_or("");
            let _ = doc.del(self.author, old_hist_key.clone()).await;
            if !suffix.is_empty() {
                let old_hblob = format!("{HBLOB_PREFIX}{store}/{game_id}/{suffix}");
                let _ = doc.del(self.author, old_hblob).await;
                let old_tag = format!("save-hist:{store}:{game_id}:{suffix}");
                let _ = self.blobs.tags().delete(old_tag.as_bytes()).await;
            }
            pruned += 1;
        }
        Ok(pruned)
    }

    pub async fn list_save_history(
        &self,
        store: &str,
        game_id: &str,
    ) -> Result<Vec<SaveManifest>> {
        let doc = self
            .active_doc
            .read()
            .await
            .clone()
            .ok_or_else(|| anyhow!("iroh sync is not paired"))?;
        self.sync_if_stale(Duration::from_secs(3)).await;

        let peers = self.collect_peer_ids(&doc).await;
        let prefix = format!("{HIST_PREFIX}{store}/{game_id}/");
        let stream = doc.get_many(Query::key_prefix(prefix)).await?;
        tokio::pin!(stream);

        let mut versions: Vec<SaveManifest> = Vec::new();
        let mut seen_keys: HashSet<(String, u64)> = HashSet::new();

        while let Some(entry_res) = stream.next().await {
            let entry = match entry_res {
                Ok(e) => e,
                Err(_) => continue,
            };
            if entry.content_len() == 0 {
                continue;
            }
            let Ok(bytes) = self.read_blob_bytes(entry.content_hash(), &peers).await else {
                continue;
            };
            if let Ok(manifest) = serde_json::from_slice::<SaveManifest>(&bytes) {
                let dedupe = (
                    manifest.archive_hash.clone(),
                    (manifest.updated_at * 1000.0) as u64,
                );
                if seen_keys.insert(dedupe) {
                    versions.push(manifest);
                }
            }
        }

        if let Ok(Some(latest)) = self.latest_manifest(store, game_id).await {
            let dedupe = (
                latest.archive_hash.clone(),
                (latest.updated_at * 1000.0) as u64,
            );
            if seen_keys.insert(dedupe) {
                versions.push(latest);
            }
        }

        versions.sort_by(|a, b| {
            b.updated_at
                .partial_cmp(&a.updated_at)
                .unwrap_or(std::cmp::Ordering::Equal)
        });
        versions.truncate(history_limit());
        Ok(versions)
    }

    pub async fn restore_save_version(
        &self,
        store: &str,
        game_id: &str,
        archive_hash_str: &str,
        local_dir: &Path,
    ) -> Result<PullResponse> {
        let doc = self
            .active_doc
            .read()
            .await
            .clone()
            .ok_or_else(|| anyhow!("iroh sync is not paired"))?;

        let versions = self.list_save_history(store, game_id).await?;
        let target = versions
            .into_iter()
            .find(|m| m.archive_hash == archive_hash_str)
            .ok_or_else(|| anyhow!("save snapshot {archive_hash_str} not found for {store}:{game_id}"))?;

        let archive_hash = Hash::from_str(&target.archive_hash)
            .map_err(|e| anyhow!("invalid archive hash: {e}"))?;
        let peers = self.collect_peer_ids(&doc).await;
        let archive_bytes = self.read_blob_bytes(archive_hash, &peers).await?;

        let dest = local_dir.to_path_buf();
        let extracted =
            tokio::task::spawn_blocking(move || unpack_save_archive(&archive_bytes, &dest))
                .await
                .context("unpack task join")??;

        info!(
            store = %store,
            game_id = %game_id,
            hash = %target.archive_hash,
            extracted,
            "restored historical save snapshot from iroh"
        );
        Ok(PullResponse {
            ok: true,
            extracted_files: extracted,
            manifest: Some(target),
        })
    }

    pub async fn run_gc(&self) -> Result<GcReport> {
        let doc_opt = self.active_doc.read().await.clone();
        let Some(doc) = doc_opt else {
            return Ok(GcReport {
                ok: true,
                pruned_history_keys: 0,
                pruned_tags: 0,
                retained_games: 0,
            });
        };

        let limit = history_limit();
        let mut games: HashSet<(String, String)> = HashSet::new();
        let mut live_tags: HashSet<String> = HashSet::new();

        if let Ok(stream) = doc.get_many(Query::key_prefix(META_PREFIX)).await {
            tokio::pin!(stream);
            while let Some(Ok(entry)) = stream.next().await {
                if entry.content_len() == 0 {
                    continue;
                }
                if let Ok(k) = std::str::from_utf8(entry.key()) {
                    if let Some(rest) = k.strip_prefix(META_PREFIX) {
                        if let Some((store, game_id)) = rest.split_once('/') {
                            games.insert((store.to_string(), game_id.to_string()));
                            live_tags.insert(format!("save:{store}:{game_id}"));
                        }
                    }
                }
            }
        }

        let mut pruned_history_keys = 0usize;
        for (store, game_id) in &games {
            if let Ok(n) = self.prune_game_history(&doc, store, game_id, limit).await {
                pruned_history_keys += n;
            }
        }

        if let Ok(stream) = doc.get_many(Query::key_prefix(HIST_PREFIX)).await {
            tokio::pin!(stream);
            while let Some(Ok(entry)) = stream.next().await {
                if entry.content_len() == 0 {
                    continue;
                }
                if let Ok(k) = std::str::from_utf8(entry.key()) {
                    if let Some(rest) = k.strip_prefix(HIST_PREFIX) {
                        let parts: Vec<&str> = rest.splitn(3, '/').collect();
                        if parts.len() == 3 {
                            live_tags.insert(format!(
                                "save-hist:{}:{}:{}",
                                parts[0], parts[1], parts[2]
                            ));
                        }
                    }
                }
            }
        }

        let mut pruned_tags = 0usize;
        if let Ok(tag_stream) = self.blobs.tags().list().await {
            tokio::pin!(tag_stream);
            let mut to_delete: Vec<Bytes> = Vec::new();
            while let Some(Ok(tag_info)) = tag_stream.next().await {
                if let Ok(name) = std::str::from_utf8(tag_info.name.as_ref()) {
                    if (name.starts_with("save:") || name.starts_with("save-hist:"))
                        && !live_tags.contains(name)
                    {
                        to_delete.push(tag_info.name.0.clone());
                    }
                }
            }
            for tag_bytes in to_delete {
                if self.blobs.tags().delete(tag_bytes).await.is_ok() {
                    pruned_tags += 1;
                }
            }
        }

        *self.last_gc_epoch.write().await = Some(now_epoch_f64());
        info!(
            pruned_history_keys,
            pruned_tags,
            retained_games = games.len(),
            "completed iroh save GC"
        );
        Ok(GcReport {
            ok: true,
            pruned_history_keys,
            pruned_tags,
            retained_games: games.len(),
        })
    }

    pub async fn metrics(&self) -> NodeMetrics {
        let st = self.state.read().await.clone();
        let doc_opt = self.active_doc.read().await.clone();
        let last_gc_epoch = *self.last_gc_epoch.read().await;
        let mut peers_connected = 0usize;
        let mut game_latest: std::collections::HashMap<(String, String), SaveManifest> =
            std::collections::HashMap::new();
        let mut snapshot_counts: std::collections::HashMap<(String, String), usize> =
            std::collections::HashMap::new();
        let mut total_history_snapshots = 0usize;

        if let Some(ref doc) = doc_opt {
            peers_connected = self.collect_peer_ids(doc).await.len();
            if let Ok(stream) = doc.get_many(Query::key_prefix(META_PREFIX)).await {
                tokio::pin!(stream);
                while let Some(Ok(entry)) = stream.next().await {
                    if entry.content_len() == 0 {
                        continue;
                    }
                    if let Ok(bytes) = self.blobs.blobs().get_bytes(entry.content_hash()).await {
                        if let Ok(m) = serde_json::from_slice::<SaveManifest>(&bytes) {
                            let key = (m.store.clone(), m.game_id.clone());
                            let replace = game_latest
                                .get(&key)
                                .map(|cur| m.updated_at > cur.updated_at)
                                .unwrap_or(true);
                            if replace {
                                game_latest.insert(key, m);
                            }
                        }
                    }
                }
            }
            if let Ok(stream) = doc.get_many(Query::key_prefix(HIST_PREFIX)).await {
                tokio::pin!(stream);
                let mut seen_hist: HashSet<String> = HashSet::new();
                while let Some(Ok(entry)) = stream.next().await {
                    if entry.content_len() == 0 {
                        continue;
                    }
                    if let Ok(k) = std::str::from_utf8(entry.key()) {
                        if seen_hist.insert(k.to_string()) {
                            total_history_snapshots += 1;
                            if let Some(rest) = k.strip_prefix(HIST_PREFIX) {
                                let parts: Vec<&str> = rest.splitn(3, '/').collect();
                                if parts.len() == 3 {
                                    *snapshot_counts
                                        .entry((parts[0].to_string(), parts[1].to_string()))
                                        .or_insert(0) += 1;
                                }
                            }
                        }
                    }
                }
            }
        }

        let mut total_save_bytes = 0u64;
        let mut total_archive_bytes = 0u64;
        let mut games: Vec<GameMetric> = game_latest
            .into_iter()
            .map(|(key, m)| {
                total_save_bytes = total_save_bytes.saturating_add(m.total_bytes);
                total_archive_bytes = total_archive_bytes.saturating_add(m.archive_size);
                let count = snapshot_counts.get(&key).copied().unwrap_or(1);
                GameMetric {
                    store: m.store,
                    game_id: m.game_id,
                    device_id: m.device_id,
                    updated_at: m.updated_at,
                    file_count: m.file_count,
                    total_bytes: m.total_bytes,
                    archive_size: m.archive_size,
                    snapshot_count: count,
                }
            })
            .collect();
        games.sort_by(|a, b| {
            b.updated_at
                .partial_cmp(&a.updated_at)
                .unwrap_or(std::cmp::Ordering::Equal)
        });

        NodeMetrics {
            ok: true,
            mode: if self.is_seed { "seed" } else { "daemon" }.to_string(),
            node_id: self.endpoint.id().to_string(),
            version: env!("CARGO_PKG_VERSION").to_string(),
            uptime_seconds: self.started_at.elapsed().as_secs(),
            paired: doc_opt.is_some(),
            doc_id: st.doc_id,
            peers_connected,
            saved_games_count: games.len(),
            total_history_snapshots,
            total_save_bytes,
            total_archive_bytes,
            history_limit: history_limit(),
            last_gc_epoch,
            games,
        }
    }

    pub async fn pull_save(
        &self,
        store: &str,
        game_id: &str,
        local_dir: &Path,
    ) -> Result<PullResponse> {
        let doc = self
            .active_doc
            .read()
            .await
            .clone()
            .ok_or_else(|| anyhow!("iroh sync is not paired"))?;

        self.trigger_sync().await;
        tokio::time::sleep(Duration::from_millis(300)).await;

        let Some(manifest) = self.latest_manifest(store, game_id).await? else {
            return Ok(PullResponse {
                ok: true,
                extracted_files: 0,
                manifest: None,
            });
        };

        let archive_hash = Hash::from_str(&manifest.archive_hash)
            .map_err(|e| anyhow!("invalid archive hash: {e}"))?;
        let peers = self.collect_peer_ids(&doc).await;
        let archive_bytes = self.read_blob_bytes(archive_hash, &peers).await?;

        let dest = local_dir.to_path_buf();
        let extracted =
            tokio::task::spawn_blocking(move || unpack_save_archive(&archive_bytes, &dest))
                .await
                .context("unpack task join")??;

        info!(
            store = %store,
            game_id = %game_id,
            extracted,
            "pulled save archive from iroh"
        );
        Ok(PullResponse {
            ok: true,
            extracted_files: extracted,
            manifest: Some(manifest),
        })
    }

    pub async fn shutdown(&self) {
        if let Err(err) = self.router.shutdown().await {
            warn!(error = %err, "iroh router shutdown error");
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test(flavor = "multi_thread", worker_threads = 4)]
    async fn three_node_seed_sync_survives_sender_shutdown() -> Result<()> {
        let seed_dir = tempfile::tempdir()?;
        let deck_a_dir = tempfile::tempdir()?;
        let deck_b_dir = tempfile::tempdir()?;

        let seed = IrohNode::start_with_relay(
            seed_dir.path().to_path_buf(),
            true,
            0,
            RelayMode::Disabled,
        )
        .await?;
        let (_doc_id, ticket) = seed.ensure_seed_doc(None).await?;

        // Deck A joins seed and pushes a DLsite save
        let deck_a = IrohNode::start_with_relay(
            deck_a_dir.path().to_path_buf(),
            false,
            0,
            RelayMode::Disabled,
        )
        .await?;
        deck_a.join_pairing(&ticket).await?;

        let save_src = tempfile::tempdir()?;
        fs::write(save_src.path().join("Save01.rvdata2"), b"king-exit-progress-v1")?;
        fs::write(save_src.path().join("Game.rgss3a"), b"ignore-this-asset")?;

        let push = deck_a
            .push_save(
                "dlsite",
                "RJ01554607",
                save_src.path(),
                "steamdeck-a",
                &["Save*.rvdata2".to_string()],
            )
            .await?;
        assert!(push.ok);
        assert_eq!(push.manifest.file_count, 1);

        // Give seed node a moment to replicate meta/* + blob/* before Deck A goes to sleep
        let archive_hash = Hash::from_str(&push.manifest.archive_hash)?;
        let mut seeded = false;
        for _ in 0..40 {
            if seed.blobs.blobs().has(archive_hash).await.unwrap_or(false) {
                seeded = true;
                break;
            }
            deck_a.trigger_sync().await;
            tokio::time::sleep(Duration::from_millis(250)).await;
        }
        assert!(seeded, "seed node should replicate and retain the pushed save blob");

        // Deck A goes completely offline!
        deck_a.shutdown().await;
        drop(deck_a);

        // Deck B wakes up later, joins seed, and pulls the save from TrueNAS seed alone
        let deck_b = IrohNode::start_with_relay(
            deck_b_dir.path().to_path_buf(),
            false,
            0,
            RelayMode::Disabled,
        )
        .await?;
        deck_b.join_pairing(&ticket).await?;

        let save_dst = tempfile::tempdir()?;
        let mut pulled = None;
        for _ in 0..15 {
            let res = deck_b.pull_save("dlsite", "RJ01554607", save_dst.path()).await?;
            if res.extracted_files > 0 {
                pulled = Some(res);
                break;
            }
            tokio::time::sleep(Duration::from_millis(300)).await;
        }
        let pulled = pulled.expect("Deck B should pull save from seed while Deck A is offline");
        assert_eq!(pulled.extracted_files, 1);
        assert_eq!(
            fs::read(save_dst.path().join("Save01.rvdata2"))?,
            b"king-exit-progress-v1"
        );
        assert!(!save_dst.path().join("Game.rgss3a").exists());

        deck_b.shutdown().await;
        seed.shutdown().await;
        Ok(())
    }

    #[tokio::test(flavor = "multi_thread", worker_threads = 2)]
    async fn save_history_restore_gc_and_metrics() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let node = IrohNode::start_with_relay(
            dir.path().to_path_buf(),
            false,
            0,
            RelayMode::Disabled,
        )
        .await?;
        let _ = node.create_pairing().await?;

        let src = tempfile::tempdir()?;
        fs::write(src.path().join("slot1.sav"), b"chapter-1-save")?;
        let p1 = node
            .push_save("steam", "12345", src.path(), "deck-1", &[])
            .await?;
        tokio::time::sleep(Duration::from_millis(20)).await;
        fs::write(src.path().join("slot1.sav"), b"chapter-2-save-longer")?;
        let p2 = node
            .push_save("steam", "12345", src.path(), "deck-1", &[])
            .await?;

        let hist = node.list_save_history("steam", "12345").await?;
        assert!(hist.len() >= 2, "expected at least 2 history snapshots, got {}", hist.len());
        assert_eq!(hist[0].archive_hash, p2.manifest.archive_hash);
        assert!(hist.iter().any(|m| m.archive_hash == p1.manifest.archive_hash));

        // Roll back to v1 into a fresh directory
        let dst = tempfile::tempdir()?;
        let restored = node
            .restore_save_version("steam", "12345", &p1.manifest.archive_hash, dst.path())
            .await?;
        assert_eq!(restored.extracted_files, 1);
        assert_eq!(fs::read(dst.path().join("slot1.sav"))?, b"chapter-1-save");

        let m = node.metrics().await;
        assert!(m.ok);
        assert_eq!(m.saved_games_count, 1);
        assert!(m.total_history_snapshots >= 2);
        assert!(m.total_save_bytes > 0);

        let gc = node.run_gc().await?;
        assert!(gc.ok);
        assert_eq!(gc.retained_games, 1);

        node.shutdown().await;
        Ok(())
    }

    fn build_a_record_reply(query: &[u8], ip: Ipv4Addr) -> Option<Vec<u8>> {
        if query.len() < 12 {
            return None;
        }
        // Walk QNAME labels + QTYPE (2) + QCLASS (2)
        let mut pos = 12;
        while pos < query.len() {
            let len = query[pos] as usize;
            pos += 1;
            if len == 0 {
                break;
            }
            pos = pos.checked_add(len)?;
        }
        let q_end = pos.checked_add(4)?;
        if q_end > query.len() {
            return None;
        }
        let mut resp = Vec::with_capacity(q_end + 16);
        resp.extend_from_slice(&query[..2]); // transaction ID
        resp.extend_from_slice(&[0x81, 0x80]); // standard query response, NOERROR
        resp.extend_from_slice(&[0x00, 0x01, 0x00, 0x01, 0x00, 0x00, 0x00, 0x00]);
        resp.extend_from_slice(&query[12..q_end]); // echoed question
        resp.extend_from_slice(&[0xC0, 0x0C]); // pointer to QNAME at offset 12
        resp.extend_from_slice(&[0x00, 0x01, 0x00, 0x01]); // TYPE=A, CLASS=IN
        resp.extend_from_slice(&60u32.to_be_bytes()); // TTL=60s
        resp.extend_from_slice(&[0x00, 0x04]); // RDLENGTH=4
        resp.extend_from_slice(&ip.octets());
        Some(resp)
    }

    #[tokio::test]
    async fn dns_eager_fallback_resolves_when_primary_nameserver_blackholes() -> Result<()> {
        use std::net::IpAddr;
        use iroh::dns::NameserverConfig;
        use tokio::net::UdpSocket;

        // Primary nameserver silently drops all UDP queries (simulates VPN/filtered DNS).
        let blackhole = UdpSocket::bind("127.0.0.1:0").await?;
        let blackhole_addr = blackhole.local_addr()?;

        // Fallback nameserver answers immediately with a deterministic A record.
        let expected_ip = Ipv4Addr::new(198, 51, 100, 42);
        let fallback = UdpSocket::bind("127.0.0.1:0").await?;
        let fallback_addr = fallback.local_addr()?;
        let server_task = tokio::spawn(async move {
            let mut buf = [0u8; 512];
            while let Ok((n, peer)) = fallback.recv_from(&mut buf).await {
                if let Some(reply) = build_a_record_reply(&buf[..n], expected_ip) {
                    let _ = fallback.send_to(&reply, peer).await;
                }
            }
        });

        let primary_cfg =
            NameserverConfig::udp(IpAddr::V4(Ipv4Addr::LOCALHOST)).with_port(blackhole_addr.port());
        let fallback_cfg =
            NameserverConfig::udp(IpAddr::V4(Ipv4Addr::LOCALHOST)).with_port(fallback_addr.port());

        // Regression baseline: Deferred stalls on the blackholed primary past the short timeout.
        let deferred = DnsResolver::builder()
            .add_nameserver_config(primary_cfg.clone())
            .fallback_nameserver_configs([fallback_cfg.clone()])
            .with_fallback_mode(FallbackMode::Deferred)
            .build();
        let deferred_res = deferred
            .lookup_ipv4("dns.iroh.link", Duration::from_millis(600))
            .await;
        assert!(deferred_res.is_err(), "Deferred should time out against a blackholed primary");

        // Fix: our configured Eager mode races the fallback immediately and succeeds.
        let eager = DnsResolver::builder()
            .add_nameserver_config(primary_cfg)
            .fallback_nameserver_configs([fallback_cfg])
            .with_fallback_mode(DNS_FALLBACK_MODE)
            .build();
        let ips: Vec<IpAddr> = eager
            .lookup_ipv4("dns.iroh.link", Duration::from_secs(2))
            .await?
            .collect();
        assert_eq!(ips, vec![IpAddr::V4(expected_ip)]);

        server_task.abort();
        drop(blackhole);
        Ok(())
    }
}
