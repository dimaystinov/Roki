use axum::{extract::ConnectInfo, http::StatusCode, Json};
use serde::{Deserialize, Serialize};
use std::{
    fs,
    io::{self, Write},
    net::SocketAddr,
    sync::Mutex,
    time::{SystemTime, UNIX_EPOCH},
};

static FILE_LOCK: Mutex<()> = Mutex::new(());
const PATH: &str = "fpv-clients.jsonl";
const PREVIOUS: &str = "fpv-clients.previous.jsonl";

#[derive(Deserialize, Serialize)]
pub struct Event {
    port: u16,
    level: String,
    client_ms: u64,
    message: String,
}
#[derive(Deserialize, Serialize)]
pub struct Record {
    received_ms: u64,
    ip: String,
    #[serde(flatten)]
    event: Event,
}

pub async fn receive(
    ConnectInfo(peer): ConnectInfo<SocketAddr>,
    Json(event): Json<Event>,
) -> StatusCode {
    if event.port == 0
        || !matches!(event.level.as_str(), "INFO" | "WARNING" | "ERROR")
        || event.message.is_empty()
        || event.message.len() > 3200
    {
        return StatusCode::BAD_REQUEST;
    }
    let record = Record {
        ip: peer.ip().to_string(),
        received_ms: SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_millis() as u64,
        event,
    };
    let _guard = FILE_LOCK.lock().unwrap();
    let result = (|| -> io::Result<()> {
        if fs::metadata(PATH).is_ok_and(|m| m.len() >= 2_000_000) {
            fs::rename(PATH, PREVIOUS)?;
        }
        let mut f = fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(PATH)?;
        let mut bytes = serde_json::to_vec(&record)?;
        bytes.push(b'\n');
        f.write_all(&bytes)
    })();
    if let Err(e) = result {
        eprintln!("FPV log: {e}");
        StatusCode::INTERNAL_SERVER_ERROR
    } else {
        StatusCode::NO_CONTENT
    }
}

pub async fn list(
    axum::extract::Query(q): axum::extract::Query<std::collections::HashMap<String, String>>,
) -> Result<Json<Vec<Record>>, StatusCode> {
    let port = q
        .get("port")
        .map(|p| p.parse::<u16>())
        .transpose()
        .map_err(|_| StatusCode::BAD_REQUEST)?;
    let _guard = FILE_LOCK.lock().unwrap();
    let mut records = Vec::new();
    for file in [PATH, PREVIOUS] {
        let data = match fs::read_to_string(file) {
            Ok(v) => v,
            Err(e) if e.kind() == io::ErrorKind::NotFound => continue,
            Err(_) => return Err(StatusCode::INTERNAL_SERVER_ERROR),
        };
        records.extend(
            data.lines()
                .rev()
                .filter_map(|line| serde_json::from_str::<Record>(line).ok())
                .filter(|r| port.is_none_or(|p| p == r.event.port))
                .take(200 - records.len()),
        );
        if records.len() == 200 {
            break;
        }
    }
    Ok(Json(records))
}
