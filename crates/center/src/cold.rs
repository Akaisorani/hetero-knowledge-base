//! Content-addressed center storage. Never accept an endpoint, path or method from a peer.
use anyhow::{Result, ensure};
use base64::{Engine, engine::general_purpose::STANDARD};
use object_store::aws::{AwsAuthorizer, AwsCredential};
use reqwest::{Client, Method, StatusCode};
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};

const LIMIT: usize = 4 * 1024 * 1024;

// Do not serialize reqwest errors: they can contain the full private object URL.
pub(super) fn diagnostic(error: &anyhow::Error) -> String {
    if let Some(e) = error.downcast_ref::<reqwest::Error>() {
        return if e.is_timeout() { "timeout" } else { "network" }.into();
    }
    if let Some(status) = error.downcast_ref::<StatusCode>() {
        let method = error.to_string();
        if matches!(method.as_str(), "HEAD" | "PUT" | "GET") {
            return format!("{}_{}", method, status.as_u16());
        }
    }
    match error.to_string().as_str() {
        "invalid OSS settings" | "invalid center store" => "settings",
        "oversize block" => "oversize",
        "invalid block" | "invalid digest" => "checksum",
        "invalid block length" => "length",
        "invalid existing object" => "conflict",
        _ => "rejected",
    }
    .into()
}

fn check_status(method: &'static str, status: StatusCode) -> Result<()> {
    if status == StatusCode::OK || (method == "PUT" && status.is_success()) {
        return Ok(());
    }
    Err(anyhow::Error::msg(status).context(method))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Store {
    bucket: String,
    region: String,
    internal: bool,
    #[serde(default)]
    namespace: String,
    endpoint: Option<String>,
    key_id: String,
    secret: String,
}
fn is_hex(s: &str, len: usize) -> bool {
    s.len() == len
        && s.bytes()
            .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
}
fn name(s: &str, len: usize) -> bool {
    (3..=len).contains(&s.len())
        && !s.starts_with('-')
        && !s.ends_with('-')
        && s.bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
}
impl Store {
    fn verify_account(&self) -> Result<()> {
        ensure!(
            (name(&self.bucket, 63)
                || (self.endpoint.is_some()
                    && name(&self.bucket.replace('.', "-"), 63)
                    && !self.bucket.contains("..")))
                && name(&self.region, 49)
                && self.region.as_bytes()[0].is_ascii_lowercase()
                && !self.key_id.is_empty()
                && self
                    .key_id
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_'))
                && !self.secret.is_empty(),
            "invalid OSS settings"
        );
        Ok(())
    }
    pub(super) fn validate(&self) -> Result<()> {
        self.verify_account()?;
        ensure!(
            self.endpoint.is_none() && is_hex(&self.namespace, 32),
            "invalid center store"
        );
        Ok(())
    }
    fn origin(&self) -> String {
        let suffix = if self.internal { "-internal" } else { "" };
        format!(
            "https://{}.oss-{}{}.aliyuncs.com",
            self.bucket, self.region, suffix
        )
    }
    fn url(&self, key: &str) -> String {
        format!(
            "{}/hkb-server/{}/cold/blocks/{}",
            self.origin(),
            self.namespace,
            key
        )
    }
    async fn request(
        &self,
        client: &Client,
        method: Method,
        url: &str,
        payload: Vec<u8>,
    ) -> Result<reqwest::Response> {
        let mut request = http::Request::builder().uri(url).method(method.clone());
        if method == Method::PUT {
            request = if self.endpoint.is_some() {
                request.header("if-none-match", "*")
            } else {
                request.header("x-oss-forbid-overwrite", "true")
            }
            .header(
                "x-amz-meta-sha256",
                format!("{:x}", Sha256::digest(&payload)),
            );
        }
        let hash = Sha256::digest(&payload);
        let mut request = request.body(Vec::new().into())?;
        let creds = AwsCredential {
            key_id: self.key_id.clone(),
            secret_key: self.secret.clone(),
            token: None,
        };
        AwsAuthorizer::new(&creds, "s3", &self.region).authorize(&mut request, Some(&hash));
        Ok(client
            .request(method, url)
            .headers(request.into_parts().0.headers)
            .body(payload)
            .send()
            .await?)
    }
    pub(super) async fn run(
        &self,
        client: &Client,
        key: &str,
        data: Option<String>,
    ) -> Result<Value> {
        self.validate()?;
        ensure!(is_hex(key, 64), "invalid digest");
        self.transfer(client, &self.url(key), key, data).await
    }
    async fn transfer(
        &self,
        client: &Client,
        url: &str,
        key: &str,
        data: Option<String>,
    ) -> Result<Value> {
        if let Some(data) = data {
            let raw = STANDARD.decode(data)?;
            ensure!(raw.len() <= LIMIT, "oversize block");
            ensure!(
                format!("{:x}", Sha256::digest(&raw)) == key,
                "invalid block"
            );
            let head = self.request(client, Method::HEAD, url, vec![]).await?;
            if head.status() == StatusCode::NOT_FOUND {
                let put = self.request(client, Method::PUT, url, raw).await?;
                check_status("PUT", put.status())?;
            } else {
                check_status("HEAD", head.status())?;
                ensure!(
                    head.headers().get("content-length").and_then(|v| v
                        .to_str()
                        .ok()?
                        .parse::<usize>()
                        .ok())
                        == Some(raw.len())
                        && head
                            .headers()
                            .get("x-amz-meta-sha256")
                            .and_then(|v| v.to_str().ok())
                            == Some(key),
                    "invalid existing object"
                );
            }
            return Ok(json!(key));
        }
        let mut resp = self.request(client, Method::GET, url, vec![]).await?;
        check_status("GET", resp.status())?;
        ensure!(
            resp.content_length().is_some_and(|n| n <= LIMIT as u64),
            "invalid block length"
        );
        let mut raw = vec![];
        while let Some(bytes) = resp.chunk().await? {
            ensure!(raw.len() + bytes.len() <= LIMIT, "oversize block");
            raw.extend_from_slice(&bytes);
        }
        ensure!(
            format!("{:x}", Sha256::digest(&raw)) == key,
            "invalid block"
        );
        Ok(json!(STANDARD.encode(raw)))
    }
}

// Only local desktop profiles may select a path-style S3 endpoint.
// Public capabilities are intentionally limited to listing a prefix or
// accessing immutable digest-named blocks.
#[derive(Deserialize)]
#[serde(rename_all = "snake_case", deny_unknown_fields)]
pub(super) enum Object {
    Head(String),
    Get(String),
    Put {
        key: String,
        data: String,
    },
    List {
        prefix: String,
        max: u16,
        token: Option<String>,
    },
}
#[derive(Deserialize)]
#[serde(rename_all = "PascalCase")]
struct Page {
    #[serde(default)]
    contents: Vec<Entry>,
    is_truncated: bool,
    next_continuation_token: Option<String>,
}
#[derive(Deserialize)]
struct Entry {
    #[serde(rename = "Size")]
    size: u64,
}

fn safe_path(path: &str) -> bool {
    !path.is_empty()
        && path.len() <= 1024
        && path.split('/').all(|s| {
            !matches!(s, "" | "." | "..")
                && s.chars()
                    .all(|c| c.is_alphanumeric() || matches!(c, '-' | '_' | '.'))
        })
}
async fn bytes(mut resp: reqwest::Response, limit: usize) -> Result<Vec<u8>> {
    ensure!(
        resp.content_length().is_none_or(|n| n <= limit as u64),
        "object too large"
    );
    let mut raw = Vec::new();
    while let Some(chunk) = resp.chunk().await? {
        ensure!(raw.len() + chunk.len() <= limit, "object too large");
        raw.extend_from_slice(&chunk);
    }
    Ok(raw)
}
impl Store {
    fn base(&self) -> Result<reqwest::Url> {
        self.verify_account()?;
        if let Some(endpoint) = self.endpoint.as_ref() {
            let mut url = reqwest::Url::parse(endpoint)?;
            ensure!(
                url.host().is_some()
                    && (url.scheme() == "https"
                        || (url.scheme() == "http" && url.host_str() == Some("127.0.0.1")))
                    && url.username().is_empty()
                    && url.password().is_none()
                    && url.query().is_none()
                    && url.fragment().is_none()
                    && url.path() == "/"
                    && !self.internal,
                "unexpected endpoint"
            );
            url.set_path(&format!("/{}/", self.bucket));
            Ok(url)
        } else {
            Ok(reqwest::Url::parse(&self.origin())?)
        }
    }
    pub(super) async fn object(&self, client: &Client, action: Object) -> Result<Value> {
        const MANIFEST: usize = 64 << 20;
        let mut url = self.base()?;
        let (method, key, body) = match action {
            Object::Head(key) => (Method::HEAD, key, None),
            Object::Get(key) => (Method::GET, key, None),
            Object::Put { key, data } => (Method::PUT, key, Some(data)),
            Object::List { prefix, max, token } => {
                ensure!(
                    (1..=1000).contains(&max) && safe_path(prefix.trim_end_matches('/')),
                    "bad list"
                );
                url.query_pairs_mut()
                    .append_pair("list-type", "2")
                    .append_pair("prefix", &prefix)
                    .append_pair("max-keys", &max.to_string());
                if let Some(t) = token {
                    ensure!(t.len() < 8192, "invalid continuation");
                    url.query_pairs_mut().append_pair("continuation-token", &t);
                }
                let resp = self
                    .request(client, Method::GET, url.as_str(), vec![])
                    .await?;
                if !resp.status().is_success() {
                    return Ok(json!({"status":resp.status().as_u16()}));
                }
                let page: Page =
                    quick_xml::de::from_reader(bytes(resp, 8 << 20).await?.as_slice())?;
                ensure!(
                    page.contents.len() <= max as usize
                        && (!page.is_truncated || page.next_continuation_token.is_some()),
                    "invalid list"
                );
                return Ok(
                    json!({"Contents":page.contents.iter().map(|v|json!({"Size":v.size})).collect::<Vec<_>>(),
                    "IsTruncated":page.is_truncated,"NextContinuationToken":page.next_continuation_token}),
                );
            }
        };
        let digest = key.rsplit('/').next().unwrap_or_default();
        ensure!(safe_path(&key) && is_hex(digest, 64), "invalid object name");
        url.path_segments_mut()
            .map_err(|_| anyhow::anyhow!("invalid path"))?
            .pop_if_empty()
            .extend(key.split('/'));
        let limit = if key.contains("/blocks/") {
            8 << 20
        } else {
            MANIFEST
        };
        let mut payload = vec![];
        if let Some(data) = body {
            payload = STANDARD.decode(data)?;
            ensure!(
                payload.len() <= limit && format!("{:x}", Sha256::digest(&payload)) == digest,
                "invalid upload"
            );
        }
        let resp = self
            .request(client, method.clone(), url.as_str(), payload)
            .await?;
        if !resp.status().is_success() {
            return Ok(json!({"status":resp.status().as_u16()}));
        }
        if method == Method::PUT {
            return Ok(json!({}));
        }
        let length = resp
            .headers()
            .get("content-length")
            .and_then(|v| v.to_str().ok()?.parse::<usize>().ok())
            .ok_or_else(|| anyhow::anyhow!("missing length"))?;
        ensure!(length <= limit, "invalid length");
        if method == Method::HEAD {
            let sha = resp
                .headers()
                .get("x-amz-meta-sha256")
                .and_then(|v| v.to_str().ok());
            return Ok(json!({"ContentLength":length,"Metadata":{"sha256":sha}}));
        }
        let data = bytes(resp, limit).await?;
        ensure!(
            length == data.len() && format!("{:x}", Sha256::digest(&data)) == digest,
            "invalid download"
        );
        Ok(json!({"ContentLength":length,"Body":STANDARD.encode(data)}))
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        io::{Read, Write},
        net::TcpListener,
    };
    #[tokio::test]
    async fn immutable_roundtrip() {
        let mut store = Store {
            region: "cn-hangzhou".into(),
            bucket: "demo".into(),
            internal: false,
            namespace: "a".repeat(32),
            endpoint: None,
            key_id: "desktop-test-id".into(),
            secret: "secret".into(),
        };
        let key = format!("{:x}", Sha256::digest(b"demo"));
        assert!(store.validate().is_ok());
        assert!(
            store
                .url(&key)
                .starts_with("https://demo.oss-cn-hangzhou.aliyuncs.com/hkb-server/")
        );
        store.region.push_str(".evil");
        assert!(store.validate().is_err());
        store.region = "cn-hangzhou".into();
        let server = TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("http://{}/test", server.local_addr().unwrap());
        let digest = key.clone();
        let handle = std::thread::spawn(move || {
            for (method, status, body) in [
                ("HEAD", "404 Not Found", ""),
                ("PUT", "200 OK", ""),
                ("GET", "200 OK", "demo"),
                ("GET", "200 OK", "bad"),
                ("HEAD", "403 Forbidden", ""),
                ("GET", "302 Found", ""),
            ] {
                let (mut conn, _) = server.accept().unwrap();
                let mut buf = Vec::new();
                while !buf.ends_with(b"\r\n\r\n") {
                    let mut b = [0];
                    conn.read_exact(&mut b).unwrap();
                    buf.push(b[0]);
                }
                let text = String::from_utf8(buf).unwrap().to_ascii_lowercase();
                assert!(text.starts_with(&method.to_ascii_lowercase()));
                assert!(text.contains("authorization: aws4-hmac-sha256"));
                if method == "PUT" {
                    assert!(text.contains("x-oss-forbid-overwrite: true"));
                    assert!(text.contains(&format!("x-amz-meta-sha256: {digest}")));
                    let mut payload = [0; 4];
                    conn.read_exact(&mut payload).unwrap();
                    assert_eq!(&payload, b"demo");
                }
                write!(conn,"HTTP/1.1 {status}\r\nContent-Length: {}\r\nConnection: close\r\nLocation: /other\r\n\r\n{body}",body.len()).unwrap();
            }
        });
        let client = super::super::client().unwrap();
        let send = || store.transfer(&client, &url, &key, Some(STANDARD.encode(b"demo")));
        let read = || store.transfer(&client, &url, &key, None);
        assert_eq!(send().await.unwrap(), key);
        assert_eq!(read().await.unwrap(), STANDARD.encode(b"demo"));
        assert_eq!(diagnostic(&read().await.unwrap_err()), "checksum");
        assert_eq!(diagnostic(&send().await.unwrap_err()), "HEAD_403");
        assert_eq!(diagnostic(&read().await.unwrap_err()), "GET_302");
        handle.join().unwrap();
        let oversized = STANDARD.encode(vec![0; LIMIT + 1]);
        let error = store
            .transfer(&client, &url, &key, Some(oversized))
            .await
            .unwrap_err();
        assert_eq!(diagnostic(&error), "oversize");
        assert_eq!(
            diagnostic(&check_status("PUT", StatusCode::FORBIDDEN).unwrap_err()),
            "PUT_403"
        );
        assert_eq!(
            diagnostic(&anyhow::anyhow!("private object URL")),
            "rejected"
        );
    }
}
