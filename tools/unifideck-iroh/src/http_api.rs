//! Local Unix-socket HTTP JSON API for the Unifideck plugin & launcher.

use std::path::PathBuf;
use std::sync::Arc;
use std::time::Duration;

use axum::extract::{Path as AxumPath, State};
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post};
use axum::{Json, Router};
use serde::{Deserialize, Serialize};
use serde_json::json;

use crate::node::IrohNode;
use crate::pairing::{join_via_pin_exchange, PairingManager, DEFAULT_PAIR_PORT};

#[derive(Clone)]
pub struct ApiState {
    pub node: Arc<IrohNode>,
    pub pairing: Arc<PairingManager>,
}

#[derive(Debug, Deserialize)]
pub struct JoinRequest {
    pub ticket: String,
}

#[derive(Debug, Deserialize)]
pub struct JoinPinRequest {
    pub host: String,
    #[serde(default = "default_pair_port")]
    pub port: u16,
    pub pin: String,
}

#[derive(Debug, Deserialize)]
pub struct PushRequest {
    pub local_dir: String,
    #[serde(default = "default_device_id")]
    pub device_id: String,
    #[serde(default)]
    pub include_globs: Vec<String>,
}

#[derive(Debug, Deserialize)]
pub struct PullRequest {
    pub local_dir: String,
}

#[derive(Debug, Deserialize)]
pub struct RestoreRequest {
    pub local_dir: String,
    pub archive_hash: String,
}

#[derive(Debug, Serialize)]
struct PairCreateResponse {
    ok: bool,
    doc_id: String,
    ticket: String,
}

#[derive(Debug, Serialize)]
struct PairJoinResponse {
    ok: bool,
    doc_id: String,
}

fn default_pair_port() -> u16 {
    DEFAULT_PAIR_PORT
}

fn default_device_id() -> String {
    std::env::var("HOSTNAME").unwrap_or_else(|_| "unifideck".to_string())
}

fn api_error(status: StatusCode, err: anyhow::Error) -> Response {
    (
        status,
        Json(json!({ "ok": false, "error": format!("{err:#}") })),
    )
        .into_response()
}

async fn health(State(st): State<ApiState>) -> impl IntoResponse {
    Json(json!({
        "ok": true,
        "node_id": st.node.node_id().to_string(),
        "version": env!("CARGO_PKG_VERSION"),
    }))
}

async fn status(State(st): State<ApiState>) -> impl IntoResponse {
    Json(st.node.status().await)
}

async fn metrics(State(st): State<ApiState>) -> impl IntoResponse {
    Json(st.node.metrics().await)
}

async fn run_gc(State(st): State<ApiState>) -> Response {
    match st.node.run_gc().await {
        Ok(report) => Json(report).into_response(),
        Err(err) => api_error(StatusCode::INTERNAL_SERVER_ERROR, err),
    }
}

async fn pair_create(State(st): State<ApiState>) -> Response {
    match st.node.create_pairing().await {
        Ok((doc_id, ticket)) => Json(PairCreateResponse {
            ok: true,
            doc_id,
            ticket,
        })
        .into_response(),
        Err(err) => api_error(StatusCode::INTERNAL_SERVER_ERROR, err),
    }
}

async fn pair_join(State(st): State<ApiState>, Json(req): Json<JoinRequest>) -> Response {
    match st.node.join_pairing(&req.ticket).await {
        Ok(doc_id) => Json(PairJoinResponse { ok: true, doc_id }).into_response(),
        Err(err) => api_error(StatusCode::BAD_REQUEST, err),
    }
}

async fn pair_leave(State(st): State<ApiState>) -> Response {
    st.pairing.close_pin_pairing().await;
    st.pairing.close_web_pairing().await;
    match st.node.leave_pairing().await {
        Ok(()) => Json(json!({ "ok": true })).into_response(),
        Err(err) => api_error(StatusCode::INTERNAL_SERVER_ERROR, err),
    }
}

async fn pair_discover(State(st): State<ApiState>) -> Response {
    match st.pairing.discover_peers().await {
        Ok(peers) => Json(json!({ "ok": true, "peers": peers })).into_response(),
        Err(err) => api_error(StatusCode::INTERNAL_SERVER_ERROR, err),
    }
}

async fn pair_pin_open(State(st): State<ApiState>) -> Response {
    match st
        .pairing
        .open_pin_pairing(None, DEFAULT_PAIR_PORT, Some(Duration::from_secs(180)))
        .await
    {
        Ok(info) => Json(json!({ "ok": true, "session": info })).into_response(),
        Err(err) => api_error(StatusCode::INTERNAL_SERVER_ERROR, err),
    }
}

async fn pair_pin_close(State(st): State<ApiState>) -> Response {
    st.pairing.close_pin_pairing().await;
    Json(json!({ "ok": true })).into_response()
}

async fn pair_join_pin(
    State(st): State<ApiState>,
    Json(req): Json<JoinPinRequest>,
) -> Response {
    match join_via_pin_exchange(&st.node, &req.host, req.port, &req.pin).await {
        Ok(doc_id) => Json(PairJoinResponse { ok: true, doc_id }).into_response(),
        Err(err) => api_error(StatusCode::BAD_REQUEST, err),
    }
}

async fn pair_web_open(State(st): State<ApiState>) -> Response {
    match st.pairing.open_web_pairing(Duration::from_secs(180)).await {
        Ok(info) => Json(json!({ "ok": true, "web": info })).into_response(),
        Err(err) => api_error(StatusCode::INTERNAL_SERVER_ERROR, err),
    }
}

async fn pair_web_close(State(st): State<ApiState>) -> Response {
    st.pairing.close_web_pairing().await;
    Json(json!({ "ok": true })).into_response()
}

async fn get_save_info(
    State(st): State<ApiState>,
    AxumPath((store, game_id)): AxumPath<(String, String)>,
) -> Response {
    match st.node.get_save_info(&store, &game_id).await {
        Ok(info) => Json(info).into_response(),
        Err(err) => api_error(StatusCode::BAD_GATEWAY, err),
    }
}

async fn push_save(
    State(st): State<ApiState>,
    AxumPath((store, game_id)): AxumPath<(String, String)>,
    Json(req): Json<PushRequest>,
) -> Response {
    let dir = PathBuf::from(&req.local_dir);
    match st
        .node
        .push_save(&store, &game_id, &dir, &req.device_id, &req.include_globs)
        .await
    {
        Ok(res) => Json(res).into_response(),
        Err(err) => api_error(StatusCode::BAD_REQUEST, err),
    }
}

async fn pull_save(
    State(st): State<ApiState>,
    AxumPath((store, game_id)): AxumPath<(String, String)>,
    Json(req): Json<PullRequest>,
) -> Response {
    let dir = PathBuf::from(&req.local_dir);
    match st.node.pull_save(&store, &game_id, &dir).await {
        Ok(res) => Json(res).into_response(),
        Err(err) => api_error(StatusCode::BAD_GATEWAY, err),
    }
}

async fn list_save_history(
    State(st): State<ApiState>,
    AxumPath((store, game_id)): AxumPath<(String, String)>,
) -> Response {
    match st.node.list_save_history(&store, &game_id).await {
        Ok(versions) => Json(json!({ "ok": true, "versions": versions })).into_response(),
        Err(err) => api_error(StatusCode::BAD_GATEWAY, err),
    }
}

async fn restore_save(
    State(st): State<ApiState>,
    AxumPath((store, game_id)): AxumPath<(String, String)>,
    Json(req): Json<RestoreRequest>,
) -> Response {
    let dir = PathBuf::from(&req.local_dir);
    match st
        .node
        .restore_save_version(&store, &game_id, &req.archive_hash, &dir)
        .await
    {
        Ok(res) => Json(res).into_response(),
        Err(err) => api_error(StatusCode::BAD_REQUEST, err),
    }
}

pub fn build_router(node: Arc<IrohNode>, pairing: Arc<PairingManager>) -> Router {
    Router::new()
        .route("/health", get(health))
        .route("/status", get(status))
        .route("/metrics", get(metrics))
        .route("/gc", post(run_gc))
        .route("/pair/create", post(pair_create))
        .route("/pair/join", post(pair_join))
        .route("/pair/leave", post(pair_leave))
        .route("/pair/discover", get(pair_discover))
        .route("/pair/pin/open", post(pair_pin_open))
        .route("/pair/pin/close", post(pair_pin_close))
        .route("/pair/join-pin", post(pair_join_pin))
        .route("/pair/web/open", post(pair_web_open))
        .route("/pair/web/close", post(pair_web_close))
        .route("/saves/{store}/{game_id}", get(get_save_info))
        .route("/saves/{store}/{game_id}/push", post(push_save))
        .route("/saves/{store}/{game_id}/pull", post(pull_save))
        .route("/saves/{store}/{game_id}/history", get(list_save_history))
        .route("/saves/{store}/{game_id}/restore", post(restore_save))
        .with_state(ApiState { node, pairing })
}

pub fn build_health_router(node: Arc<IrohNode>, pairing: Arc<PairingManager>) -> Router {
    Router::new()
        .route("/health", get(health))
        .route("/status", get(status))
        .route("/metrics", get(metrics))
        .route("/gc", post(run_gc))
        .with_state(ApiState { node, pairing })
}
