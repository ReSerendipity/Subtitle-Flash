//! 健康检查：轮询本机 `GET /api/config`。
//!
//! HTTP 200 且 JSON 可解析即视为服务就绪（与是否具备权重无关，缺权重时后端
//! 仍返回 200 + engine_state=NOT_READY，由页面与壳提示，绝不伪造推理）。

use anyhow::{anyhow, Result};
use serde::{Deserialize, Serialize};
use std::io::{Read, Write};
use std::net::TcpStream;
use std::time::{Duration, Instant};

/// `/api/config` 响应中壳关心的字段（后端契约见 docs/RELEASE_PROFILE.md）。
#[derive(Debug, Clone, Default, Deserialize, Serialize)]
pub struct ServiceStatus {
    #[serde(default)]
    pub version: String,
    #[serde(default)]
    pub engine_state: String,
    #[serde(default)]
    pub engine_error: Option<String>,
    #[serde(default)]
    pub ready: bool,
    #[serde(default)]
    pub missing_weights: Vec<String>,
    #[serde(default)]
    pub models_dir: String,
    #[serde(default)]
    pub data_dir: String,
    #[serde(default)]
    pub ffmpeg: Option<String>,
    #[serde(default)]
    pub ffmpeg_available: bool,
}

impl ServiceStatus {
    /// 引擎可执行真实推理（两个 Qwen 权重齐全且未处于错误态）。
    pub fn engine_ready(&self) -> bool {
        self.engine_state == "READY"
    }
}

/// 极简本机 HTTP GET：只连 127.0.0.1，读完整响应后拆头/体。
pub fn fetch_status(port: u16, timeout: Duration) -> Result<ServiceStatus> {
    let raw = http_get(port, "/api/config", timeout)?;
    let body = parse_http_body(&raw)?;
    let status: ServiceStatus = serde_json::from_str(&body)
        .map_err(|e| anyhow!("解析 /api/config 失败：{e}；响应体前 160 字符：{}", snippet(&body)))?;
    Ok(status)
}

fn http_get(port: u16, path: &str, timeout: Duration) -> Result<String> {
    let addr = std::net::SocketAddr::from(([127, 0, 0, 1], port));
    let mut stream = TcpStream::connect_timeout(&addr, timeout)?;
    stream.set_read_timeout(Some(timeout))?;
    stream.set_write_timeout(Some(timeout))?;
    let request = format!(
        "GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\nAccept: application/json\r\n\r\n"
    );
    stream.write_all(request.as_bytes())?;
    let mut raw = String::new();
    stream.read_to_string(&mut raw)?;
    Ok(raw)
}

/// 校验状态行 200 并返回响应体；支持 Content-Length 与 chunked 两种编码。
pub fn parse_http_body(raw: &str) -> Result<String> {
    let (head, body) = raw
        .split_once("\r\n\r\n")
        .ok_or_else(|| anyhow!("响应缺少头部/正文分隔"))?;
    let status_line = head.lines().next().unwrap_or_default();
    if !status_line.starts_with("HTTP/") || !status_line.contains(" 200") {
        return Err(anyhow!("HTTP 状态异常：{status_line}"));
    }
    let chunked = head.lines().any(|line| {
        line.to_ascii_lowercase().starts_with("transfer-encoding:")
            && line.to_ascii_lowercase().contains("chunked")
    });
    if chunked {
        let mut out = String::new();
        let mut rest = body;
        loop {
            let Some((size_line, tail)) = rest.split_once("\r\n") else {
                return Err(anyhow!("chunked 响应截断"));
            };
            let size = usize::from_str_radix(size_line.trim(), 16)
                .map_err(|e| anyhow!("chunked 长度非法：{e}"))?;
            if size == 0 {
                break;
            }
            if tail.len() < size {
                return Err(anyhow!("chunked 数据不足"));
            }
            out.push_str(&tail[..size]);
            rest = tail[size..].strip_prefix("\r\n").unwrap_or(&tail[size..]);
        }
        return Ok(out);
    }
    Ok(body.to_string())
}

fn snippet(body: &str) -> String {
    body.chars().take(160).collect()
}

/// 轮询直到 `/api/config` 可解析；超时返回最后一次错误。
pub fn wait_for_ready(port: u16, timeout: Duration) -> Result<ServiceStatus> {
    let start = Instant::now();
    let mut last_error = String::from("尚未发起请求");
    while start.elapsed() < timeout {
        match fetch_status(port, Duration::from_secs(3)) {
            Ok(status) => return Ok(status),
            Err(e) => {
                last_error = format!("{e:#}");
                std::thread::sleep(Duration::from_millis(500));
            }
        }
    }
    Err(anyhow!(
        "服务启动超时（{}s）：{last_error}",
        timeout.as_secs()
    ))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_not_ready_config_body() {
        let raw = concat!(
            "HTTP/1.1 200 OK\r\ncontent-type: application/json\r\ncontent-length: 200\r\n\r\n",
            "{\"version\":\"0.1.0\",\"engine_state\":\"NOT_READY\",\"ready\":false,",
            "\"missing_weights\":[\"Qwen3-ASR-0.6B\"],\"models_dir\":\"C:\\\\m\",",
            "\"data_dir\":\"C:\\\\d\",\"ffmpeg_available\":true}"
        );
        let body = parse_http_body(raw).unwrap();
        let status: ServiceStatus = serde_json::from_str(&body).unwrap();
        assert!(!status.ready);
        assert_eq!(status.engine_state, "NOT_READY");
        assert!(!status.engine_ready());
        assert_eq!(status.missing_weights, vec!["Qwen3-ASR-0.6B".to_string()]);
        assert!(status.ffmpeg_available);
    }

    #[test]
    fn rejects_non_200() {
        let raw = "HTTP/1.1 503 Service Unavailable\r\ncontent-length: 0\r\n\r\n";
        assert!(parse_http_body(raw).is_err());
    }

    #[test]
    fn decodes_chunked_body() {
        let raw =
            "HTTP/1.1 200 OK\r\ntransfer-encoding: chunked\r\n\r\n7\r\n{\"ready\r\n4\r\n\":1}\r\n0\r\n\r\n";
        let body = parse_http_body(raw).unwrap();
        assert_eq!(body.replace("\r\n", ""), "{\"ready\":1}");
    }

    #[test]
    fn missing_header_separator_is_error() {
        assert!(parse_http_body("HTTP/1.1 200 OK").is_err());
    }
}
