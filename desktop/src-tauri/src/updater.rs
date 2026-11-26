//! 桌面更新（单一完整包路线）。
//!
//! 官网下载与客户端「检查更新」都指向同一个 `Subtitle-Flash-Setup-v{version}.exe`
//! （与外置数据分卷同目录）；权重 1.8 GB×2 不入包，见 docs/RELEASE_PROFILE.md。
//!
//! 自更新七步：自动检测 → 弹窗提示 → 用户点击授权 → 下载完整包 + SHA256 →
//! 应用有序退出 → NSIS `/S` 安装 → **安装器按 `/RELAUNCH` 拉起应用**。
//! 第 7 步不能由将死的应用完成，必须托付给安装器。
//!
//! 事件契约（前端 `desktop-bridge.js` 消费）：
//! - `update-progress` `{stage, message}` —— 下载/校验/启动安装器
//! - `update-installing` `{version, message}` —— 应用即将退出，安装完自动重启

use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::Duration;

use anyhow::{anyhow, Context, Result};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use tauri::{AppHandle, Emitter};

/// 可在发版/ forks 中覆盖：`SUBTITLE_FLASH_UPDATE_REPO=owner/repo`。
pub const DEFAULT_REPO: &str = "ReSerendipity/Subtitle-Flash";
pub const ASSET_TEMPLATE: &str = "Subtitle-Flash-Setup-v{version}.exe";
const API_TIMEOUT: Duration = Duration::from_secs(15);
const DOWNLOAD_TIMEOUT: Duration = Duration::from_secs(600);

#[derive(Debug, Clone, Deserialize)]
struct GhAsset {
    name: String,
    browser_download_url: String,
    #[serde(default)]
    size: u64,
    #[serde(default)]
    digest: String,
}

#[derive(Debug, Clone, Deserialize)]
struct GhRelease {
    tag_name: String,
    #[serde(default)]
    body: String,
    #[serde(default)]
    assets: Vec<GhAsset>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct UpdateInfo {
    pub version: String,
    pub current: String,
    pub changelog: String,
    pub url: String,
    pub sha256: String,
    #[serde(default)]
    pub size: u64,
    pub asset_name: String,
}

#[derive(Debug, Clone, Serialize)]
pub struct UpdateProgress {
    pub stage: String,
    pub message: String,
}

fn emit_progress(app: &AppHandle, stage: &str, message: &str) {
    let _ = app.emit(
        "update-progress",
        UpdateProgress {
            stage: stage.to_string(),
            message: message.to_string(),
        },
    );
}

pub fn repo_slug() -> String {
    std::env::var("SUBTITLE_FLASH_UPDATE_REPO")
        .ok()
        .filter(|s| !s.trim().is_empty() && s.contains('/'))
        .unwrap_or_else(|| DEFAULT_REPO.to_string())
}

pub fn asset_name(version: &str) -> String {
    ASSET_TEMPLATE.replace("{version}", version)
}

pub fn normalize_version(tag: &str) -> String {
    tag.trim().trim_start_matches('v').trim().to_string()
}

pub fn is_newer(current: &str, remote: &str) -> bool {
    let parse = |s: &str| semver::Version::parse(s).ok();
    match (parse(current), parse(remote)) {
        (Some(a), Some(b)) => b > a,
        _ => false,
    }
}

/// 给安装器的参数：`/S` 静默 + `/RELAUNCH` 让安装器装完自动拉起应用。
pub fn installer_args() -> Vec<&'static str> {
    vec!["/S", "/RELAUNCH"]
}

fn client(timeout: Duration) -> Result<reqwest::blocking::Client> {
    reqwest::blocking::Client::builder()
        .timeout(timeout)
        .build()
        .context("构造 HTTP 客户端失败")
}

fn sha256_hex(bytes: &[u8]) -> String {
    hex::encode(Sha256::digest(bytes))
}

fn find_asset<'a>(release: &'a GhRelease, version: &str) -> Result<&'a GhAsset> {
    let expected = asset_name(version);
    release
        .assets
        .iter()
        .find(|a| a.name == expected)
        .ok_or_else(|| anyhow!("Release 缺少资产 {expected}（单一完整包路线）"))
}

/// 检查更新：只认精确完整 exe 名，不再回退任何增量 zip。
pub fn check_update() -> Result<Option<UpdateInfo>> {
    let url = format!(
        "https://api.github.com/repos/{}/releases/latest",
        repo_slug()
    );
    let release: GhRelease = client(API_TIMEOUT)?
        .get(&url)
        .header("User-Agent", "subtitle-flash-updater")
        .send()?
        .error_for_status()?
        .json()
        .context("解析 GitHub Release 失败")?;

    let version = normalize_version(&release.tag_name);
    let current = env!("CARGO_PKG_VERSION").to_string();
    if !is_newer(&current, &version) {
        return Ok(None);
    }
    let asset = find_asset(&release, &version)?;
    // 先克隆所需字段，避免在构造返回值时仍持有对 release 的借用。
    let asset_name = asset.name.clone();
    let asset_url = asset.browser_download_url.clone();
    let asset_size = asset.size;

    // GitHub 可能直接给 digest=sha256:...；否则取同 Release 的 .sha256 资产。
    let mut digest = asset
        .digest
        .strip_prefix("sha256:")
        .unwrap_or("")
        .trim()
        .to_lowercase();
    if digest.is_empty() {
        let checksum_name = format!("{}.sha256", asset_name);
        if let Some(checksum) = release.assets.iter().find(|a| a.name == checksum_name) {
            let text = client(API_TIMEOUT)?
                .get(&checksum.browser_download_url)
                .header("User-Agent", "subtitle-flash-updater")
                .send()?
                .error_for_status()?
                .text()?;
            digest = text
                .split_whitespace()
                .next()
                .unwrap_or("")
                .trim()
                .to_lowercase();
        }
    }
    if digest.is_empty() {
        return Err(anyhow!("Release 未提供 SHA256（{}），拒绝安装", asset_name));
    }

    Ok(Some(UpdateInfo {
        version,
        current,
        changelog: release.body,
        url: asset_url,
        sha256: digest,
        size: asset_size,
        asset_name,
    }))
}

#[tauri::command]
pub async fn check_update_command(app: AppHandle) -> Result<Option<UpdateInfo>, String> {
    emit_progress(&app, "check", "正在检查更新…");
    tauri::async_runtime::spawn_blocking(check_update)
        .await
        .map_err(|e| e.to_string())?
        .map_err(|e| e.to_string())
}

/// 下载 → SHA256 → 事件 → 独立进程启动安装器 → 有序退出。
#[tauri::command]
pub async fn install_update(app: AppHandle, info: UpdateInfo) -> Result<(), String> {
    emit_progress(&app, "download", "正在下载完整安装包…");
    let bytes = tauri::async_runtime::spawn_blocking({
        let url = info.url.clone();
        move || -> Result<Vec<u8>> {
            Ok(client(DOWNLOAD_TIMEOUT)?
                .get(&url)
                .header("User-Agent", "subtitle-flash-updater")
                .send()?
                .error_for_status()?
                .bytes()?
                .to_vec())
        }
    })
    .await
    .map_err(|e| e.to_string())?
    .map_err(|e| e.to_string())?;

    emit_progress(&app, "verify", "正在校验 SHA256…");
    let actual = sha256_hex(&bytes);
    if actual != info.sha256 {
        return Err(format!("SHA256 不匹配：expected={} actual={}", info.sha256, actual));
    }

    let target = update_dir().join(&info.asset_name);
    tauri::async_runtime::spawn_blocking({
        let bytes = bytes.clone();
        let target = target.clone();
        move || -> Result<()> {
            if let Some(parent) = target.parent() {
                fs::create_dir_all(parent)?;
            }
            let mut file = fs::File::create(&target)?;
            file.write_all(&bytes)?;
            file.flush()?;
            Ok(())
        }
    })
    .await
    .map_err(|e| e.to_string())?
    .map_err(|e| e.to_string())?;

    emit_progress(&app, "install", "安装包已就绪，正在启动安装程序…");
    let _ = app.emit(
        "update-installing",
        serde_json::json!({
            "version": info.version,
            "message": "应用即将关闭，安装程序将自动完成更新并重新启动本应用。",
        }),
    );

    tauri::async_runtime::spawn_blocking(move || launch_installer(&target))
        .await
        .map_err(|e| e.to_string())?
        .map_err(|e| e.to_string())?;

    // 事件已发出，安装器已独立存活；安装器负责重启，壳有序退出。
    std::process::exit(0);
}

pub fn update_dir() -> PathBuf {
    crate::paths::data_dir().join("updates")
}

#[cfg(windows)]
pub fn launch_installer(exe: &Path) -> Result<()> {
    use std::os::windows::process::CommandExt;
    const DETACHED_PROCESS: u32 = 0x0000_0008;
    const CREATE_NEW_PROCESS_GROUP: u32 = 0x0000_0200;
    let mut cmd = std::process::Command::new(exe);
    cmd.args(installer_args())
        .creation_flags(DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP)
        .spawn()
        .context("启动 NSIS 安装器失败")?;
    Ok(())
}

#[cfg(not(windows))]
pub fn launch_installer(exe: &Path) -> Result<()> {
    let mut cmd = std::process::Command::new(exe);
    cmd.args(installer_args())
        .spawn()
        .context("启动安装器失败")?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn installer_args_are_silent_and_relaunch() {
        assert_eq!(installer_args(), vec!["/S", "/RELAUNCH"]);
    }

    #[test]
    fn asset_name_is_single_full_installer() {
        assert_eq!(asset_name("0.2.0"), "Subtitle-Flash-Setup-v0.2.0.exe");
        assert!(!ASSET_TEMPLATE.contains("zip"));
    }

    #[test]
    fn version_normalization_and_compare() {
        assert_eq!(normalize_version("  v0.2.1  "), "0.2.1");
        assert!(is_newer("0.1.0", "0.2.0"));
        assert!(!is_newer("0.2.0", "0.1.0"));
        assert!(!is_newer("x", "0.2.0"));
    }

    #[test]
    fn repo_slug_default_is_family_owner() {
        assert_eq!(DEFAULT_REPO, "ReSerendipity/Subtitle-Flash");
        assert!(repo_slug().contains('/'));
    }
}
