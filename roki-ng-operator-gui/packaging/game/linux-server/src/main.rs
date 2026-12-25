mod fpv_logs;
use axum::{
    body::Bytes,
    extract::{DefaultBodyLimit, State},
    http::{HeaderMap, StatusCode},
    response::{IntoResponse, Response},
    routing::{get, post},
    Json, Router,
};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{
    fs, io,
    process::{Child, Command, Stdio},
    sync::{Arc, Mutex},
    time::Duration,
};

fn addresses() -> Vec<std::net::Ipv4Addr> {
    std::env::var("ROKI_MATCH_IPS")
        .unwrap_or_else(|_| "127.0.0.1".into())
        .split(',')
        .map(|part| part.trim().parse().expect("Invalid ROKI_MATCH_IPS IPv4 address"))
        .collect()
}
fn page() -> String {
    let options = addresses().iter().map(|ip| format!("<option>{ip}</option>")).collect::<String>();
    include_str!("../index.html").replace("<!--MATCH_IPS-->", &options)
}
fn settings() -> Value {
    let cfg = status_file("settings.json");
    if serde_json::from_value::<Config>(cfg.clone()).is_ok_and(|config| config.valid()) {
        return cfg;
    }
    json!({"players":["manual","simple","roki2soccer","manual","simple","simple"],
        "field":"plain","ip":addresses()[0].to_string(),"port":18094,"seconds":300})
}
#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Config {
    players: [String; 6],
    field: String,
    ip: String,
    port: u16,
    seconds: u32,
}
impl Config {
    fn valid(&self) -> bool {
        self.players
            .iter()
            .all(|p| matches!(p.as_str(), "manual" | "simple" | "roki2soccer"))
            && matches!(
                self.field.as_str(),
                "plain" | "large" | "stripes" | "spectators"
            )
            && addresses().iter().any(|ip| ip.to_string() == self.ip)
            && (1024..=65530).contains(&self.port)
            && (5..=3600).contains(&self.seconds)
    }
}
struct Jobs {
    game: Option<Child>,
    install: Option<Child>,
    install_state: String,
    game_state: String,
}
type App = Arc<Mutex<Jobs>>;
fn refresh(j: &mut Jobs) -> io::Result<()> {
    if let Some(p) = &mut j.install {
        if let Some(s) = p.try_wait()? {
            j.install_state = if s.success() {
                "Установлено"
            } else {
                "Ошибка установки"
            }
            .into();
            j.install = None;
        }
    }
    if let Some(p) = &mut j.game {
        if let Some(s) = p.try_wait()? {
            j.game_state = if s.success() {
                "Завершён"
            } else {
                "Ошибка матча"
            }
            .into();
            j.game = None;
        }
    }
    Ok(())
}
fn stop(j: &mut Jobs) -> io::Result<()> {
    if let Some(p) = &mut j.game {
        if p.try_wait()?.is_none() {
            p.kill()?;
        }
        p.wait()?;
    }
    j.game = None;
    j.game_state = "Остановлен".into();
    Ok(())
}
fn spawn(cmd: &str, arg: &str, log: &str) -> io::Result<Child> {
    let out = fs::File::create(log)?;
    Command::new(cmd)
        .arg(arg)
        .stdout(out.try_clone()?)
        .stderr(out)
        .stdin(Stdio::null())
        .spawn()
}
fn status_file(path: &str) -> Value {
    fs::read(path)
        .ok()
        .and_then(|b| serde_json::from_slice(&b).ok())
        .unwrap_or(json!({}))
}
async fn status(State(s): State<App>) -> Json<Value> {
    let mut j = s.lock().unwrap();
    let _ = refresh(&mut j);
    Json(
        json!({"active":j.game.is_some(),"state":j.game_state,"cfg":settings(),"stats":status_file("stats.json"),
    "installing":j.install.is_some(),"installation":j.install_state,"version":"football-1.1.0"}),
    )
}
async fn action(State(s): State<App>, uri: axum::http::Uri, h: HeaderMap, b: Bytes) -> Response {
    if !h
        .get("content-type")
        .and_then(|v| v.to_str().ok())
        .and_then(|v| v.split(';').next())
        .is_some_and(|v| v.trim().eq_ignore_ascii_case("application/json"))
    {
        return StatusCode::UNSUPPORTED_MEDIA_TYPE.into_response();
    }
    let mut j = s.lock().unwrap();
    let mut run = || -> io::Result<StatusCode> {
        refresh(&mut j)?;
        if j.install.is_some() {
            return Ok(StatusCode::CONFLICT);
        }
        match uri.path() {
            "/install" => {
                if j.game.is_some() {
                    return Ok(StatusCode::CONFLICT);
                }
                j.install = Some(spawn("/bin/bash", "install-engine.sh", "install.log")?);
                j.install_state = "Идёт установка".into();
            }
            "/restart-server" => {
                if j.game.is_some() {
                    return Ok(StatusCode::CONFLICT);
                }
                tokio::spawn(async {
                    tokio::time::sleep(Duration::from_millis(300)).await;
                    std::process::exit(75);
                });
            }
            "/stop" => stop(&mut j)?,
            "/settings" | "/start" | "/restart" => {
                let Ok(c) = serde_json::from_slice::<Config>(&b) else {
                    return Ok(StatusCode::BAD_REQUEST);
                };
                if !c.valid() {
                    return Ok(StatusCode::BAD_REQUEST);
                }
                if j.game.is_some() && uri.path() != "/restart" {
                    return Ok(StatusCode::CONFLICT);
                }
                fs::write("settings.tmp", serde_json::to_vec(&c)?)?;
                stop(&mut j)?;
                fs::rename("settings.tmp", "settings.json")?;
                if uri.path() == "/settings" {
                    return Ok(StatusCode::OK);
                }
                for path in ["stats.json", "field.jpg"] {
                    if let Err(e) = fs::remove_file(path) {
                        if e.kind() != io::ErrorKind::NotFound {
                            return Err(e);
                        }
                    }
                }
                j.game = Some(spawn("linux-env/bin/python", "match.py", "match.log")?);
                j.game_state = "Идёт матч".into();
            }
            _ => return Ok(StatusCode::NOT_FOUND),
        }
        Ok(StatusCode::OK)
    };

    match run() {
        Ok(code) => code.into_response(),
        Err(e) => {
            eprintln!("{e}");
            StatusCode::INTERNAL_SERVER_ERROR.into_response()
        }
    }
}
async fn windows_fpv() -> Response {
    use tokio::io::AsyncReadExt;
    let Ok(file) = tokio::fs::File::open("Roki-FPV-Diagnostics.zip").await else {
        return StatusCode::NOT_FOUND.into_response();
    };
    let stream = futures_util::stream::try_unfold(file, |mut file| async move {
        let mut chunk = vec![0; 65536];
        let len = file.read(&mut chunk).await?;
        chunk.truncate(len);
        Ok::<_, io::Error>((len > 0).then_some((chunk, file)))
    });
    (
        [("content-type", "application/zip")],
        axum::body::Body::from_stream(stream),
    )
        .into_response()
}
async fn picture() -> Response {
    match fs::read("field.jpg") {
        Ok(b) => (
            [
                ("content-type", "image/jpeg"),
                ("cache-control", "no-store"),
            ],
            b,
        )
            .into_response(),
        Err(_) => StatusCode::NOT_FOUND.into_response(),
    }
}
#[tokio::main]
async fn main() -> io::Result<()> {
    let s = Arc::new(Mutex::new(Jobs {
        game: None,
        install: None,
        install_state: "Готово".into(),
        game_state: "Остановлен".into(),
    }));
    let app = Router::new()
        .route(
            "/",
            get(|| async { axum::response::Html(page()) }),
        )
        .route("/status", get(status))
        .route(
            "/fpv-logs",
            get(|| async { axum::response::Html(include_str!("../fpv-logs.html")) }),
        )
        .route("/api/fpv-logs", get(fpv_logs::list).post(fpv_logs::receive))
        .route("/Roki-FPV-Diagnostics.zip", get(windows_fpv))
        .route("/field.jpg", get(picture))
        .route("/start", post(action))
        .route("/restart", post(action))
        .route("/stop", post(action))
        .route("/install", post(action))
        .route("/settings", post(action))
        .route("/restart-server", post(action))
        .layer(DefaultBodyLimit::max(4096))
        .with_state(s);
    for ip in addresses() {
        let router = app.clone();
        tokio::spawn(async move {
            loop {
                match tokio::net::TcpListener::bind((ip, 8088)).await {
                    Ok(l) => {
                        let _ = axum::serve(
                            l,
                            router
                                .clone()
                                .into_make_service_with_connect_info::<std::net::SocketAddr>(),
                        )
                        .await;
                    }
                    Err(e) => eprintln!("{ip}: {e}"),
                };
                tokio::time::sleep(Duration::from_secs(3)).await;
            }
        });
    }
    std::future::pending().await
}
