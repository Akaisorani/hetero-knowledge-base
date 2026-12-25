//! A fixed loopback destination and an allowlist in both directions.
//! No redirects, proxies, arbitrary headers or replay of interrupted requests.
use super::{MAX, read, write};
use anyhow::{Context, Result, ensure};
use bytes::Bytes;
use http_body_util::{BodyExt, Full, Limited};
use hyper::{Request, Response, body::Incoming, service::service_fn};
use hyper_util::rt::TokioIo;
use serde::{Deserialize, Serialize};
use std::{collections::BTreeMap, convert::Infallible, net::Ipv4Addr, time::Duration};
use tokio::{
    net::{TcpListener, TcpStream},
    sync::{mpsc, oneshot},
    time::timeout,
};

const BODY: usize = 1024 * 1024;
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Message {
    method: String,
    path: String,
    headers: BTreeMap<String, String>,
    body: String,
}
#[derive(Deserialize, Serialize)]
struct Reply {
    status: u16,
    body: String,
}
#[derive(Deserialize)]
struct Start {
    port: u16,
}

fn allowed(method: &str, path: &str) -> bool {
    matches!(
        (method, path),
        ("GET" | "POST", "/mcp")
            | ("GET", "/v1/workspaces" | "/v1/info")
            | ("POST", "/v1/enroll" | "/v1/transfer" | "/v1/admin")
    )
}
fn permitted(name: &str) -> bool {
    matches!(
        name,
        "authorization"
            | "mcp-protocol-version"
            | "x-heterokb-host"
            | "x-heterokb-version"
            | "accept"
    )
}
async fn send(port: u16, msg: Message) -> Result<Reply> {
    ensure!(
        allowed(&msg.method, &msg.path) && msg.body.len() <= BODY,
        "invalid request"
    );
    let mut request = Request::builder()
        .uri(msg.path)
        .method(msg.method.as_str())
        .header("host", format!("127.0.0.1:{port}"))
        .header("content-type", "application/json");
    for (k, v) in msg.headers {
        ensure!(permitted(&k), "unauthorized header");
        request = request.header(k, v);
    }
    let request = request.body(Full::new(Bytes::from(msg.body)))?;
    let sock = TcpStream::connect((Ipv4Addr::LOCALHOST, port)).await?;
    let (mut sender, conn) = hyper::client::conn::http1::handshake(TokioIo::new(sock)).await?;
    tokio::spawn(conn);
    let response = sender.send_request(request).await?;
    let status = response.status().as_u16();
    let data = Limited::new(response.into_body(), 2 * BODY)
        .collect()
        .await
        .map_err(|_| anyhow::anyhow!("invalid response"))?
        .to_bytes();
    Ok(Reply {
        status,
        body: String::from_utf8(data.to_vec())?,
    })
}
pub(super) async fn forward() -> Result<()> {
    let mut src = tokio::io::stdin();
    let mut out = tokio::io::stdout();
    let start: Start = serde_json::from_slice(&read(&mut src, 64).await?)?;
    ensure!(start.port > 0, "invalid port");
    loop {
        let msg: Message = serde_json::from_slice(&read(&mut src, MAX).await?)?;
        let response = timeout(Duration::from_secs(45), send(start.port, msg)).await??;
        write(&mut out, &serde_json::to_vec(&response)?).await?;
    }
}

type Job = (Message, oneshot::Sender<Reply>);
async fn submit(
    port: u16,
    req: Request<Incoming>,
    tx: mpsc::Sender<Job>,
) -> std::result::Result<Reply, u16> {
    let h = req.headers();
    if h.contains_key("origin")
        || h.get("host").and_then(|s| s.to_str().ok()) != Some(format!("127.0.0.1:{port}").as_str())
    {
        return Err(403);
    }
    let method = req.method().as_str().to_owned();
    let path = req.uri().to_string();
    if !allowed(&method, &path) {
        return Err(404);
    }
    let mut headers = BTreeMap::new();
    for (name, value) in h {
        if permitted(name.as_str())
            && headers
                .insert(
                    name.to_string(),
                    value.to_str().map_err(|_| 400u16)?.to_owned(),
                )
                .is_some()
        {
            return Err(400);
        }
    }
    let bytes = Limited::new(req.into_body(), BODY)
        .collect()
        .await
        .map_err(|_| 413u16)?
        .to_bytes();
    let body = String::from_utf8(bytes.to_vec()).map_err(|_| 400u16)?;
    let (reply, rx) = oneshot::channel();
    tx.try_send((
        Message {
            method,
            path,
            body,
            headers,
        },
        reply,
    ))
    .map_err(|_| 503u16)?;
    rx.await.map_err(|_| 502u16)
}
async fn serve(socket: TcpStream, port: u16, tx: mpsc::Sender<Job>) {
    let service = service_fn(move |req| {
        let request = submit(port, req, tx.clone());
        async move {
            let reply = request.await.unwrap_or_else(|status| Reply {
                status,
                body: String::new(),
            });
            let response = Response::builder()
                .status(reply.status)
                .header("cache-control", "no-store")
                .header("content-type", "application/json")
                .body(Full::new(Bytes::from(reply.body)))
                .unwrap_or_else(|_| Response::new(Full::new(Bytes::new())));
            Ok::<_, Infallible>(response)
        }
    });
    let _ = timeout(
        Duration::from_secs(90),
        hyper::server::conn::http1::Builder::new()
            .keep_alive(false)
            .serve_connection(TokioIo::new(socket), service),
    )
    .await;
}
pub(super) async fn proxy() -> Result<()> {
    let mut src = tokio::io::stdin();
    let mut out = tokio::io::stdout();
    let start: Start = serde_json::from_slice(&read(&mut src, 64).await?)?;
    let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, start.port)).await?;
    let port = listener.local_addr()?.port();
    write(
        &mut out,
        &serde_json::to_vec(&serde_json::json!({"port":port}))?,
    )
    .await?;
    let (tx, mut rx) = mpsc::channel::<Job>(16);
    let mut tasks = tokio::task::JoinSet::new();
    loop {
        tokio::select! {
            socket=listener.accept(),if tasks.len()<32=>{
                tasks.spawn(serve(socket?.0,port,tx.clone()));
            }
            Some(_)=tasks.join_next(),if !tasks.is_empty()=>()
            ,
            Some((msg,reply))=rx.recv()=>{
                if reply.is_closed(){continue}
                write(&mut out,&serde_json::to_vec(&msg)?).await?;
                let response:Reply=serde_json::from_slice(&timeout(Duration::from_secs(70),read(&mut src,MAX)).await??)?;
                ensure!((100..=599).contains(&response.status)&&response.body.len()<=BODY*2,"bad reply");
                let _=reply.send(response);
            }
            // No unsolicited parent messages. EOF closes the listener on parent exit.
            byte=tokio::io::AsyncReadExt::read_u8(&mut src)=>{
                byte.context("parent closed")?;
                anyhow::bail!("unsolicited reply")
            }
        }
    }
}
#[test]
fn paths_are_exact() {
    assert!(allowed("POST", "/mcp"));
    assert!(!allowed("POST", "/mcp?x"));
    assert!(!allowed("GET", "http://example.org/mcp"));
    assert!(!permitted("cookie"));
}
