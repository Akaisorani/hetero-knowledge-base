//! Data-only WebRTC endpoint. The parent forwards SDP over the authenticated
//! channel. The wire format is identical to the encrypted relay's framing.
mod control;
mod http;
use anyhow::{Context, Result, ensure};
use bytes::Bytes;
use serde::Deserialize;
use std::{sync::Arc, time::Duration};
use tokio::{
    io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt},
    sync::{Notify, mpsc},
    time::{sleep, timeout},
};
use webrtc::{
    api::APIBuilder,
    data_channel::{RTCDataChannel, data_channel_state::RTCDataChannelState},
    ice_transport::ice_server::RTCIceServer,
    peer_connection::{
        configuration::RTCConfiguration, peer_connection_state::RTCPeerConnectionState,
        sdp::session_description::RTCSessionDescription,
    },
};

const MAX: usize = 4 * 1024 * 1024;
const CHUNK: usize = 16384;
const SIGNAL: usize = 128 * 1024;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Start {
    offer: Option<RTCSessionDescription>,
    stun: Option<String>,
    timeout_ms: u64,
}
fn size(header: [u8; 4], limit: usize) -> Result<usize> {
    let n = u32::from_be_bytes(header) as usize;
    ensure!(n > 0 && n <= limit, "invalid frame");
    Ok(n)
}
async fn read(src: &mut (impl AsyncRead + Unpin), limit: usize) -> Result<Vec<u8>> {
    let mut header = [0; 4];
    src.read_exact(&mut header).await?;
    let len = size(header, limit)?;
    let mut data = vec![0; len];
    src.read_exact(&mut data).await?;
    Ok(data)
}
async fn write(dst: &mut (impl AsyncWrite + Unpin), data: &[u8]) -> Result<()> {
    ensure!(data.len() <= MAX, "oversized frame");
    dst.write_u32(data.len() as u32).await?;
    dst.write_all(data).await?;
    dst.flush().await?;
    Ok(())
}
#[derive(Clone)]
struct Events {
    ready: mpsc::Sender<Arc<RTCDataChannel>>,
    packets: mpsc::Sender<Option<Bytes>>,
    done: Arc<Notify>,
}
impl Events {
    fn bind(self, dc: Arc<RTCDataChannel>) {
        if dc.label() != "kb" || !dc.ordered() {
            self.done.notify_one();
            return;
        }
        let packets = self.packets.clone();
        dc.on_close(Box::new(move || {
            // Queue orderly close behind any final chunks. Only a complete
            // frame boundary may become a successful EOF on the host pipe.
            let packets = packets.clone();
            Box::pin(async move {
                let _ = packets.send(None).await;
            })
        }));
        let done = self.done.clone();
        dc.on_message(Box::new(move |msg| {
            let done = done.clone();
            let packets = self.packets.clone();
            Box::pin(async move {
                if msg.is_string
                    || msg.data.is_empty()
                    || msg.data.len() > CHUNK
                    || packets.send(Some(msg.data)).await.is_err()
                {
                    done.notify_one();
                }
            })
        }));
        let weak = Arc::downgrade(&dc);
        dc.on_open(Box::new(move || {
            Box::pin(async move {
                if let Some(dc) = weak.upgrade()
                    && self.ready.try_send(dc).is_err()
                {
                    self.done.notify_one();
                }
            })
        }));
    }
}
async fn outgoing(mut input: tokio::io::Stdin, dc: Arc<RTCDataChannel>) -> Result<()> {
    loop {
        let data = read(&mut input, MAX).await?;
        let mut frame = Vec::with_capacity(data.len() + 4);
        frame.extend_from_slice(&(data.len() as u32).to_be_bytes());
        frame.extend(data);
        let mut frame = Bytes::from(frame);
        while !frame.is_empty() {
            while dc.buffered_amount().await > 262144 {
                ensure!(dc.ready_state() == RTCDataChannelState::Open, "closed");
                sleep(Duration::from_millis(5)).await;
            }
            let chunk = frame.split_to(frame.len().min(CHUNK));
            let n = dc.send(&chunk).await?;
            ensure!(n == chunk.len(), "incomplete write");
        }
    }
}
#[derive(Default)]
struct Buffer(Vec<u8>);
impl Buffer {
    fn push(&mut self, chunk: &[u8]) -> Result<Option<Vec<u8>>> {
        ensure!(self.0.len() + chunk.len() <= MAX + 4, "frame overflow");
        self.0.extend_from_slice(chunk);
        if self.0.len() < 4 {
            return Ok(None);
        }
        let n = size(self.0[..4].try_into()?, MAX)?;
        ensure!(self.0.len() <= n + 4, "multiple frames");
        Ok((self.0.len() == n + 4).then(|| std::mem::take(&mut self.0)))
    }
}
async fn incoming(
    mut output: impl AsyncWrite + Unpin,
    mut packets: mpsc::Receiver<Option<Bytes>>,
) -> Result<()> {
    let mut buffer = Buffer::default();
    while let Some(chunk) = packets.recv().await.context("transport stopped")? {
        if let Some(data) = buffer.push(&chunk)? {
            output.write_all(&data).await?;
            output.flush().await?;
        }
    }
    ensure!(buffer.0.is_empty(), "truncated frame");
    Ok(())
}
async fn run() -> Result<()> {
    let mut input = tokio::io::stdin();
    let mut output = tokio::io::stdout();
    let start: Start = serde_json::from_slice(&read(&mut input, SIGNAL).await?)?;
    let mut cfg = RTCConfiguration::default();
    if let Some(url) = start.stun {
        ensure!(
            url.starts_with("stun:") && url.len() <= 512,
            "invalid STUN server"
        );
        cfg.ice_servers.push(RTCIceServer {
            urls: vec![url],
            ..Default::default()
        });
    }
    let pc = APIBuilder::new().build().new_peer_connection(cfg).await?;
    let (ready, mut channel) = mpsc::channel(1);
    let (packets, rx) = mpsc::channel(32);
    let done = Arc::new(Notify::new());
    let disconnected = done.clone();
    pc.on_peer_connection_state_change(Box::new(move |state| {
        if matches!(
            state,
            RTCPeerConnectionState::Failed | RTCPeerConnectionState::Closed
        ) {
            disconnected.notify_one();
        }
        Box::pin(async {})
    }));
    let events = Events {
        ready,
        packets,
        done: done.clone(),
    };
    let answerer = start.offer.is_some();
    let description = if let Some(offer) = start.offer {
        let mut events = Some(events);
        pc.on_data_channel(Box::new(move |dc| {
            if let Some(events) = events.take() {
                events.bind(dc);
            }
            Box::pin(async {})
        }));
        pc.set_remote_description(offer).await?;
        pc.create_answer(None).await?
    } else {
        events.bind(pc.create_data_channel("kb", None).await?);
        pc.create_offer(None).await?
    };
    let mut complete = pc.gathering_complete_promise().await;
    pc.set_local_description(description).await?;
    timeout(Duration::from_secs(10), complete.recv()).await?;
    let desc = pc.local_description().await.context("no local SDP")?;
    write(&mut output, &serde_json::to_vec(&desc)?).await?;
    if !answerer {
        let answer = serde_json::from_slice(&read(&mut input, SIGNAL).await?)?;
        pc.set_remote_description(answer).await?;
    }
    let wait = Duration::from_millis(start.timeout_ms.min(30000));
    let dc = timeout(wait, channel.recv()).await.ok().flatten();
    write(
        &mut output,
        if dc.is_some() {
            br#"{"ready":true}"#
        } else {
            br#"{"ready":false}"#
        },
    )
    .await?;
    let result = if let Some(dc) = dc {
        tokio::select! {
            result=outgoing(input,dc)=>result,
            result=incoming(output,rx)=>result,
            _=done.notified()=>Err(anyhow::anyhow!("transport failed")),
        }
    } else {
        Ok(())
    };
    // Closing stdin is how the desktop ends a one-shot request. Tear down the
    // data channel even on EOF so the remote host can release its session slot.
    pc.close().await?;
    result
}
fn main() {
    // A closed channel can leave an OS stdin read blocked until the parent sees EOF.
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .unwrap();
    let result = runtime.block_on(async {
        match std::env::args().nth(1).as_deref() {
            None => run().await,
            Some("control") => control::run().await,
            Some("forward") => http::forward().await,
            Some("proxy") => http::proxy().await,
            _ => anyhow::bail!("unknown transport"),
        }
    });
    runtime.shutdown_background();
    if result.is_err() {
        std::process::exit(1)
    }
}
#[test]
fn framing() {
    let mut b = Buffer::default();
    assert!(b.push(&[0, 0]).unwrap().is_none());
    assert!(b.push(&[0, 3, 1]).unwrap().is_none());
    assert_eq!(b.push(&[2, 3]).unwrap().unwrap()[4..], [1, 2, 3]);
    assert!(Buffer::default().push(&[0; 4]).is_err());
    assert!(Buffer::default().push(&[0, 0, 0, 1, 0, 1]).is_err());
    assert!(
        Buffer::default()
            .push(&((MAX + 1) as u32).to_be_bytes())
            .is_err()
    );
}

#[tokio::test]
async fn closes_only_between_frames() {
    for data in [&[0, 0, 0, 1, 42][..], &[0, 0], &[0, 0, 0, 1]] {
        let (tx, rx) = mpsc::channel(2);
        tx.send(Some(Bytes::copy_from_slice(data))).await.unwrap();
        tx.send(None).await.unwrap();
        let mut buf = Vec::new();
        assert_eq!(incoming(&mut buf, rx).await.is_ok(), data.len() == 5);
    }
}
