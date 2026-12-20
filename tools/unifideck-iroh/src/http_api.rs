//! Local Unix-socket HTTP JSON API for the Unifideck plugin & launcher.

use std::path::PathBuf;
use std::sync::Arc;

use axum::extract::{Path as AxumPath, State};
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post};
use axum::{Json, Router};
use serde::{Deserialize, Serialize};
use serde_json::json;

use crate::node::IrohNode;

#[derive(Debug, Deserialize)]
pub struct JoinRequest {
    pub ticket: String,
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

async fn health(State(node): State<Arc<IrohNode>>) -> impl IntoResponse {
    Json(json!({
        "ok": true,
        "node_id": node.node_id().to_string(),
        "version": env!("CARGO_PKG_VERSION"),
    }))
}

async fn status(State(node): State<Arc<IrohNode>>) -> impl IntoResponse {
    Json(node.status().await)
}

async fn pair_create(State(node): State<Arc<IrohNode>>) -> Response {
    match node.create_pairing().await {
        Ok((doc_id, ticket)) => Json(PairCreateResponse {
            ok: true,
            doc_id,
            ticket,
        })
        .into_response(),
        Err(err) => api_error(StatusCode::INTERNAL_SERVER_ERROR, err),
    }
}

async fn pair_join(
    State(node): State<Arc<IrohNode>>,
    Json(req): Json<JoinRequest>,
) -> Response {
    match node.join_pairing(&req.ticket).await {
        Ok(doc_id) => Json(PairJoinResponse { ok: true, doc_id }).into_response(),
        Err(err) => api_error(StatusCode::BAD_REQUEST, err),
    }
}

async fn pair_leave(State(node): State<Arc<IrohNode>>) -> Response {
    match node.leave_pairing().await {
        Ok(()) => Json(json!({ "ok": true })).into_response(),
        Err(err) => api_error(StatusCode::INTERNAL_SERVER_ERROR, err),
    }
}

async fn get_save_info(
    State(node): State<Arc<IrohNode>>,
    AxumPath((store, game_id)): AxumPath<(String, String)>,
) -> Response {
    match node.get_save_info(&store, &game_id).await {
        Ok(info) => Json(info).into_response(),
        Err(err) => api_error(StatusCode::BAD_GATEWAY, err),
    }
}

async fn push_save(
    State(node): State<Arc<IrohNode>>,
    AxumPath((store, game_id)): AxumPath<(String, String)>,
    Json(req): Json<PushRequest>,
) -> Response {
    let dir = PathBuf::from(&req.local_dir);
    match node
        .push_save(&store, &game_id, &dir, &req.device_id, &req.include_globs)
        .await
    {
        Ok(res) => Json(res).into_response(),
        Err(err) => api_error(StatusCode::BAD_REQUEST, err),
    }
}

async fn pull_save(
    State(node): State<Arc<IrohNode>>,
    AxumPath((store, game_id)): AxumPath<(String, String)>,
    Json(req): Json<PullRequest>,
) -> Response {
    let dir = PathBuf::from(&req.local_dir);
    match node.pull_save(&store, &game_id, &dir).await {
        Ok(res) => Json(res).into_response(),
        Err(err) => api_error(StatusCode::BAD_GATEWAY, err),
    }
}

pub fn build_router(node: Arc<IrohNode>) -> Router {
    Router::new()
        .route("/health", get(health))
        .route("/status", get(status))
        .route("/pair/create", post(pair_create))
        .route("/pair/join", post(pair_join))
        .route("/pair/leave", post(pair_leave))
        .route("/saves/{store}/{game_id}", get(get_save_info))
        .route("/saves/{store}/{game_id}/push", post(push_save))
        .route("/saves/{store}/{game_id}/pull", post(pull_save))
        .with_state(node)
}

pub fn build_health_router(node: Arc<IrohNode>) -> Router {
    Router::new()
        .route("/health", get(health))
        .route("/status", get(status))
        .with_state(node)
}
