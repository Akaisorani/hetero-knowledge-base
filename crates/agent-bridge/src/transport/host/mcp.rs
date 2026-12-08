//! Stateless Streamable HTTP transport for authenticated native MCP clients.
use super::{Access, ApiError, Host, bearer_access, exposed, invoke_tool, requires_write};
use crate::{Fault, list_tools, protocol};
use axum::{
    Json,
    body::Bytes,
    extract::State,
    http::{HeaderMap, HeaderValue, StatusCode, header},
    response::{IntoResponse, Response},
};
use serde_json::{Value, json};

fn authorize(host: &Host, headers: &HeaderMap) -> Result<Access, ApiError> {
    // This service supports native clients. Browser origins are outside that trust boundary.
    if headers.contains_key(header::ORIGIN) {
        return Err(ApiError(StatusCode::FORBIDDEN, "origin_not_allowed"));
    }
    let access = bearer_access(host, headers)?;
    if let Some(version) = headers.get("mcp-protocol-version")
        && !version.to_str().is_ok_and(supported_version)
    {
        return Err(ApiError(StatusCode::BAD_REQUEST, "unsupported_mcp_version"));
    }
    Ok(access)
}

fn supported_version(version: &str) -> bool {
    protocol::VERSIONS.contains(&version) && version != "2024-11-05"
}

fn http_response(mut response: Response) -> Response {
    let headers = response.headers_mut();
    headers.insert(header::CACHE_CONTROL, HeaderValue::from_static("no-store"));
    if response.status() == StatusCode::UNAUTHORIZED {
        response.headers_mut().insert(
            header::WWW_AUTHENTICATE,
            HeaderValue::from_static("Bearer realm=\"heterokb\""),
        );
    }
    response
}

pub(super) async fn no_stream(State(host): State<Host>, headers: HeaderMap) -> Response {
    let response = authorize(&host, &headers).map_or_else(IntoResponse::into_response, |_| {
        let mut response = StatusCode::METHOD_NOT_ALLOWED.into_response();
        response
            .headers_mut()
            .insert(header::ALLOW, HeaderValue::from_static("POST"));
        response
    });
    http_response(response)
}

pub(super) async fn post(State(host): State<Host>, headers: HeaderMap, body: Bytes) -> Response {
    let response = match authorize(&host, &headers) {
        Ok(access) => handle(&host, access, &headers, &body).await,
        Err(error) => error.into_response(),
    };
    http_response(response)
}

async fn handle(host: &Host, mut access: Access, headers: &HeaderMap, body: &[u8]) -> Response {
    if !headers
        .get(header::CONTENT_TYPE)
        .and_then(|value| value.to_str().ok())
        .is_some_and(|value| {
            value
                .split(';')
                .next()
                .unwrap_or_default()
                .trim()
                .eq_ignore_ascii_case("application/json")
        })
    {
        return StatusCode::UNSUPPORTED_MEDIA_TYPE.into_response();
    }
    let Ok(message) = serde_json::from_slice::<Value>(body) else {
        return (
            StatusCode::BAD_REQUEST,
            Json(protocol::error(&Value::Null, -32700, "Parse error")),
        )
            .into_response();
    };
    let Some(method) = message["method"]
        .as_str()
        .filter(|_| message["jsonrpc"] == "2.0")
    else {
        return (
            StatusCode::BAD_REQUEST,
            Json(protocol::error(&Value::Null, -32600, "Invalid Request")),
        )
            .into_response();
    };
    let Some(id) = message.get("id") else {
        // There are no server-initiated requests or connection-bound notifications.
        return StatusCode::ACCEPTED.into_response();
    };
    if !id.is_string() && !id.is_i64() {
        return (
            StatusCode::BAD_REQUEST,
            Json(protocol::error(&Value::Null, -32600, "Invalid request id")),
        )
            .into_response();
    }
    let params = &message["params"];
    let invalid_params = || protocol::error(id, -32602, "Invalid params");
    let reply = match method {
        _ if !params.is_null() && !params.is_object() => invalid_params(),
        "initialize" => match params["protocolVersion"].as_str() {
            Some(version) => protocol::ok(
                id,
                json!({
                    "protocolVersion":if supported_version(version) {version} else {protocol::VERSIONS[0]},
                    "capabilities":{"tools":{}},
                    "serverInfo":{"name":"heterokb","version":env!("CARGO_PKG_VERSION")}
                }),
            ),
            None => invalid_params(),
        },
        "ping" => protocol::ok(id, json!({})),
        "tools/list" if params.get("cursor").is_none() => {
            let tools: Vec<_> = list_tools(&access.p)
                .into_iter()
                .filter(|tool| {
                    tool["name"]
                        .as_str()
                        .is_some_and(|name| exposed(&access, name))
                })
                .collect();
            protocol::ok(id, json!({"tools":tools}))
        }
        "tools/list" => invalid_params(),
        "tools/call" => match params["name"].as_str() {
            Some(name) if params.get("arguments").is_none_or(Value::is_object) => {
                let args = params
                    .get("arguments")
                    .cloned()
                    .unwrap_or_else(|| json!({}));
                let result = if access.authorize(requires_write(name)).is_ok() {
                    invoke_tool(host, &access, name, &args).await
                } else {
                    Err(Fault("permission_denied").into())
                };
                protocol::ok(id, protocol::tool_result(result))
            }
            _ => invalid_params(),
        },
        _ => protocol::error(id, -32601, "Method not found"),
    };
    Json(reply).into_response()
}
