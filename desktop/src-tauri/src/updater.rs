//! 桌面更新（单一完整安装资产集）。
//!
//! 官网下载与客户端「检查更新」都指向同一套 Release 资产：唯一
//! `Subtitle-Flash-Setup-v{version}.exe`、`Subtitle-Flash-Data.7z.001..NNN`
//! 与 `SHA256SUMS`。NSIS 安装段强制要求数据分卷与 Setup 同目录，缺卷直接 Abort，
//! 所以客户端自更新必须下载并逐文件校验整个资产集，只取 Setup 一定装不上。
//!
//! 自更新七步：自动检测 → 弹窗提示 → 用户点击授权 → 下载完整资产集并校验 →
//! 应用有序退出 → NSIS `/S` 安装 → **安装器按 `/RELAUNCH` 拉起应用**。
//! 第 7 步不能由将死的应用完成，必须托付给安装器。
//!
//! 事件契约（前端 `index.html` / `desktop-bridge.js` 消费）：
//! - `update-progress` `{stage, message, ratio?}` —— 下载/校验/启动安装器
//! - `update-installing` `{version, message}` —— 应用即将退出，安装完自动重启

use std::collections::{BTreeMap, HashMap, HashSet};
use std::fs::{self, File};
use std::io::{Read, Write};
use std::net::IpAddr;
use std::path::{Path, PathBuf};
use std::time::Duration;

use anyhow::{anyhow, Context, Result};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use tauri::{AppHandle, Emitter, Manager};

/// 可在发版 / fork 中覆盖：`SUBTITLE_FLASH_UPDATE_REPO=owner/repo`。
pub const DEFAULT_REPO: &str = "ReSerendipity/Subtitle-Flash";
/// 唯一完整安装包名模板。
pub const ASSET_TEMPLATE: &str = "Subtitle-Flash-Setup-v{version}.exe";
/// 外置数据分卷前缀，卷号固定三位（`.001..NNN`）。
pub const DATA_PREFIX: &str = "Subtitle-Flash-Data.7z.";
/// 覆盖 Setup 与全部分卷的校验清单，由 `scripts/build_desktop_bundle.ps1` 生成。
pub const SUMS_NAME: &str = "SHA256SUMS";
pub const SUMS_SIG_NAME: &str = "SHA256SUMS.sig";
/// FAM-07：发布信任根（SSH Ed25519，Windows 自带 ssh-keygen 可验签）。
const RELEASE_SIGNER_ID: &str = "family-release-2026";
const RELEASE_ALLOWED_SIGNER: &str =
    "family-release-2026 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIMGlF9rRXZkJ8wXwa/cRV/5xYMHZAKx7f1EV0R/OLacl family-release-2026";

const API_TIMEOUT: Duration = Duration::from_secs(15);
const DOWNLOAD_TIMEOUT: Duration = Duration::from_secs(3600);
const USER_AGENT: &str = "subtitle-flash-updater";
const STREAM_CHUNK: usize = 64 * 1024;
const MAX_REDIRECTS: usize = 5;
const API_HOST: &str = "api.github.com";
const ASSET_HOSTS: &[&str] = &[
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
];

/// 资产在完整安装集里的角色。
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum AssetKind {
    Setup,
    Data,
    Sums,
    Signature,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct UpdateAsset {
    pub name: String,
    pub url: String,
    #[serde(default)]
    pub size: u64,
    pub kind: AssetKind,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct UpdateInfo {
    pub version: String,
    pub current: String,
    #[serde(default)]
    pub changelog: String,
    pub assets: Vec<UpdateAsset>,
    #[serde(default)]
    pub total_bytes: u64,
}

#[derive(Debug, Clone, Serialize)]
pub struct UpdateProgress {
    pub stage: String,
    pub message: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub ratio: Option<f64>,
}

#[derive(Debug, Clone, Deserialize)]
struct GhAsset {
    name: String,
    browser_download_url: String,
    #[serde(default)]
    size: u64,
}

#[derive(Debug, Clone, Deserialize)]
struct GhRelease {
    tag_name: String,
    #[serde(default)]
    body: String,
    #[serde(default)]
    assets: Vec<GhAsset>,
}

/// Release → 待下载资产集（校验通过后才允许交给下载器）。
struct ReleasePlan {
    version: String,
    changelog: String,
    assets: Vec<UpdateAsset>,
    signature: UpdateAsset,
    total_bytes: u64,
}

fn emit_progress(app: &AppHandle, stage: &str, message: &str, ratio: Option<f64>) {
    let _ = app.emit(
        "update-progress",
        UpdateProgress {
            stage: stage.to_string(),
            message: message.to_string(),
            ratio,
        },
    );
}

pub fn repo_slug() -> String {
    std::env::var("SUBTITLE_FLASH_UPDATE_REPO")
        .ok()
        .filter(|s| !s.trim().is_empty() && s.contains('/'))
        .unwrap_or_else(|| DEFAULT_REPO.to_string())
}

/// Setup 精确文件名（唯一合法安装包名）。
pub fn setup_name(version: &str) -> String {
    ASSET_TEMPLATE.replace("{version}", version)
}

/// 三位卷号的数据分卷名。
pub fn volume_name(index: u32) -> String {
    format!("{DATA_PREFIX}{index:03}")
}

/// 从文件名解析卷号；非 `前缀 + 3 位数字` 一律视为非分卷资产。
fn volume_index(name: &str) -> Option<u32> {
    let suffix = name.strip_prefix(DATA_PREFIX)?;
    if suffix.len() != 3 || !suffix.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    let index = suffix.parse::<u32>().ok()?;
    if index == 0 {
        return None;
    }
    Some(index)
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

fn validate_https_url(url: &reqwest::Url, allowed_hosts: &[&str]) -> Result<()> {
    if url.scheme() != "https" {
        return Err(anyhow!("更新 URL 必须使用 HTTPS：{url}"));
    }
    if !url.username().is_empty() || url.password().is_some() || url.authority().contains('@') {
        return Err(anyhow!("更新 URL 禁止 userinfo：{url}"));
    }
    if url.port_or_known_default() != Some(443) {
        return Err(anyhow!("更新 URL 必须使用 443 端口：{url}"));
    }
    let host = url
        .host_str()
        .ok_or_else(|| anyhow!("更新 URL 缺少主机：{url}"))?;
    if host.parse::<IpAddr>().is_ok() {
        return Err(anyhow!("更新 URL 禁止 IP 字面量：{url}"));
    }
    if !allowed_hosts.contains(&host) {
        return Err(anyhow!("更新 URL 主机不在白名单：{host}"));
    }
    Ok(())
}

fn validate_asset_url(asset: &UpdateAsset) -> Result<()> {
    let url = reqwest::Url::parse(&asset.url)
        .with_context(|| format!("更新资产 URL 非法：{}（{}）", asset.name, asset.url))?;
    validate_https_url(&url, ASSET_HOSTS)
        .with_context(|| format!("更新资产 URL 校验失败：{}（{}）", asset.name, asset.url))
}

fn client(
    timeout: Duration,
    allowed_hosts: Vec<String>,
) -> Result<reqwest::blocking::Client> {
    reqwest::blocking::Client::builder()
        .user_agent(USER_AGENT)
        .timeout(timeout)
        .redirect(reqwest::redirect::Policy::custom(move |attempt| {
            if attempt.previous().len() > MAX_REDIRECTS {
                return attempt.error("更新请求重定向次数过多");
            }
            let allowed: Vec<&str> = allowed_hosts.iter().map(String::as_str).collect();
            if let Err(error) = validate_https_url(attempt.url(), &allowed) {
                return attempt.error(error.to_string());
            }
            attempt.follow()
        }))
        .build()
        .context("构造 HTTP 客户端失败")
}

fn asset_sort_key(asset: &UpdateAsset) -> (u8, u32) {
    match asset.kind {
        AssetKind::Signature => (0, 0),
        AssetKind::Sums => (0, 1),
        AssetKind::Setup => (1, 0),
        AssetKind::Data => (2, volume_index(&asset.name).unwrap_or(0)),
    }
}

/// 完整安装资产集校验：唯一 Setup、`.001..NNN` 连续、唯一 SHA256SUMS、无重复名、
/// 无资产集外文件名、URL 只允许 `https://`。
///
/// `resolve` 与 `install` 共用同一判定，避免前端回传的资产列表被裁剪、替换或注入
/// 明文/本地路径下载源。
fn validate_set(version: &str, assets: &[UpdateAsset]) -> Result<()> {
    for (index, asset) in assets.iter().enumerate() {
        if assets[..index].iter().any(|prev| prev.name == asset.name) {
            return Err(anyhow!("更新资产重复：{}", asset.name));
        }
    }

    let wanted = setup_name(version);
    for asset in assets {
        let expected_kind = if asset.name == wanted {
            AssetKind::Setup
        } else if asset.name == SUMS_NAME {
            AssetKind::Sums
        } else if asset.name == SUMS_SIG_NAME {
            AssetKind::Signature
        } else if volume_index(&asset.name).is_some() {
            AssetKind::Data
        } else {
            return Err(anyhow!(
                "更新资产集含未知资产 {}（只接受唯一 Setup、连续数据分卷、{SUMS_NAME} 与 {SUMS_SIG_NAME}）",
                asset.name
            ));
        };
        if asset.kind != expected_kind {
            return Err(anyhow!(
                "更新资产 kind/name 不一致：{} 标为 {:?}，应为 {:?}",
                asset.name,
                asset.kind,
                expected_kind
            ));
        }
        validate_asset_url(asset)?;
    }

    if assets.iter().filter(|a| a.name == wanted).count() != 1 {
        return Err(anyhow!("更新资产集缺少唯一完整安装包 {wanted}"));
    }

    let mut volumes: BTreeMap<u32, &str> = BTreeMap::new();
    for asset in assets {
        if let Some(index) = volume_index(&asset.name) {
            volumes.insert(index, asset.name.as_str());
        }
    }
    if volumes.is_empty() {
        return Err(anyhow!("更新资产集缺少数据分卷 {DATA_PREFIX}001..NNN"));
    }
    for (expected, index) in (1u32..).zip(volumes.keys()) {
        if *index != expected {
            return Err(anyhow!(
                "数据分卷号不连续：缺少 {}（已见卷号 {:03}）",
                volume_name(expected),
                index
            ));
        }
    }
    if assets.iter().filter(|a| a.name == SUMS_NAME).count() != 1 {
        return Err(anyhow!("更新资产集缺少唯一 {SUMS_NAME}"));
    }
    Ok(())
}

/// 解析 Release：只认完整安装集，绝不回退增量 zip 或任意 exe。
fn plan_release(release: &GhRelease) -> Result<ReleasePlan> {
    let version = normalize_version(&release.tag_name);
    if semver::Version::parse(&version).is_err() {
        return Err(anyhow!("Release tag 不是合法版本号：{}", release.tag_name));
    }
    let wanted = setup_name(&version);
    let mut assets = Vec::new();
    let mut signature: Option<UpdateAsset> = None;
    for asset in &release.assets {
        let is_signature = asset.name == SUMS_SIG_NAME;
        let kind = if asset.name == wanted {
            AssetKind::Setup
        } else if asset.name == SUMS_NAME {
            AssetKind::Sums
        } else if is_signature {
            AssetKind::Signature
        } else if volume_index(&asset.name).is_some() {
            AssetKind::Data
        } else {
            // 其它资产（增量 zip、逐文件 .sha256、说明文件等）一律不参与更新。
            continue;
        };
        let item = UpdateAsset {
            name: asset.name.clone(),
            url: asset.browser_download_url.clone(),
            size: asset.size,
            kind,
        };
        if is_signature {
            signature = Some(item);
        } else {
            assets.push(item);
        }
    }
    let signature = signature.ok_or_else(|| anyhow!("Release 缺少 {SUMS_SIG_NAME}，拒绝未签名更新"))?;
    validate_asset_url(&signature)?;
    validate_set(&version, &assets)?;
    assets.sort_by_key(asset_sort_key);
    let total_bytes = assets.iter().map(|a| a.size).sum();
    Ok(ReleasePlan {
        version,
        changelog: release.body.clone(),
        assets,
        signature,
        total_bytes,
    })
}

/// FAM-12：候选项必须 https、443、无 userinfo、非 IP 字面量。
fn family_base_candidate(raw: &str) -> Option<String> {
    let value = family_core::updater::normalize_api_base(raw)?;
    let url = reqwest::Url::parse(&value).ok()?;
    let host = url.host_str()?.to_string();
    validate_https_url(&url, &[host.as_str()]).ok()?;
    Some(value)
}

fn family_api_base() -> String {
    std::env::var("FAMILY_UPDATE_API_BASE")
        .ok()
        .and_then(|raw| family_base_candidate(&raw))
        .unwrap_or_else(|| format!("https://{API_HOST}"))
}

fn family_api_host() -> String {
    reqwest::Url::parse(&family_api_base())
        .ok()
        .and_then(|url| url.host_str().map(str::to_string))
        .unwrap_or_else(|| API_HOST.to_string())
}

fn api_release_url() -> Result<reqwest::Url> {
    let url = reqwest::Url::parse(&format!(
        "{}/repos/{}/releases/latest",
        family_api_base(),
        repo_slug()
    ))
    .context("构造 GitHub Release API URL 失败")?;
    let host = family_api_host();
    validate_https_url(&url, &[host.as_str()])?;
    Ok(url)
}

fn fetch_latest_release() -> Result<GhRelease> {
    client(API_TIMEOUT, vec![family_api_host()])?
        .get(api_release_url()?)
        .send()
        .context("检查更新请求失败")?
        .error_for_status()
        .context("GitHub Release 返回错误状态")?
        .json()
        .context("解析 GitHub Release 失败")
}

/// 检查更新：解析完整资产集；已是最新版本时不因历史资产缺失而报错。
pub fn check_update() -> Result<Option<UpdateInfo>> {
    let release = fetch_latest_release()?;
    let current = env!("CARGO_PKG_VERSION").to_string();
    if !is_newer(&current, &normalize_version(&release.tag_name)) {
        return Ok(None);
    }
    let plan = plan_release(&release)?;
    Ok(Some(UpdateInfo {
        version: plan.version,
        current,
        changelog: plan.changelog,
        assets: plan.assets,
        total_bytes: plan.total_bytes,
    }))
}

/// FAM-13：启动静默检查；`FAMILY_AUTO_CHECK_UPDATE=0/false/off/no` 可关。
fn auto_check_enabled() -> bool {
    !matches!(
        std::env::var("FAMILY_AUTO_CHECK_UPDATE")
            .unwrap_or_default()
            .trim()
            .to_ascii_lowercase()
            .as_str(),
        "0" | "false" | "off" | "no"
    )
}

/// 启动时调用：失败只记日志，不打断主流程。
pub fn auto_check(app: AppHandle) {
    if !auto_check_enabled() {
        log::info!("自动检查更新已关闭（FAMILY_AUTO_CHECK_UPDATE）");
        return;
    }
    match check_update() {
        Ok(Some(info)) => {
            log::info!("发现新版本 v{}", info.version);
            let _ = app.emit("update-available", &info);
        }
        Ok(None) => log::info!("启动自动检查：已是最新版本"),
        Err(error) => log::warn!("启动自动检查失败（静默）: {error:#}"),
    }
}

#[tauri::command]
pub async fn check_update_command(app: AppHandle) -> Result<Option<UpdateInfo>, String> {
    emit_progress(&app, "check", "正在检查更新…", None);
    tauri::async_runtime::spawn_blocking(check_update)
        .await
        .map_err(|e| e.to_string())?
        .map_err(|e| e.to_string())
}

/// 下载根：`%LOCALAPPDATA%\Subtitle-Flash\updates`，可用 `SUBTITLE_FLASH_UPDATES_DIR` 覆盖。
fn updates_root() -> PathBuf {
    crate::paths::env_path(
        "SUBTITLE_FLASH_UPDATES_DIR",
        crate::paths::local_app_dir().join("updates"),
    )
}

fn updates_dir_with(root: &Path, version: &str) -> PathBuf {
    root.join(version)
}

/// 单一版本目录：`...\updates\<version>`，Setup 与全部分卷必须落在同一层。
pub fn updates_dir(version: &str) -> PathBuf {
    updates_dir_with(&updates_root(), version)
}

/// 安装入口的最终守卫：版本号必须是 semver，资产集必须完整（拒绝路径穿越）。
pub fn validate_install_target(version: &str, assets: &[UpdateAsset]) -> Result<()> {
    semver::Version::parse(version).map_err(|_| anyhow!("更新版本号非法：{version}"))?;
    validate_set(version, assets)
}

/// FAM-13：安装前磁盘预检。Windows 直接问 kernel32，避免 PowerShell 启动开销。
#[cfg(windows)]
fn available_disk_bytes(path: &Path) -> Option<u64> {
    use std::os::windows::ffi::OsStrExt;
    #[link(name = "kernel32")]
    extern "system" {
        fn GetDiskFreeSpaceExW(
            lpDirectoryName: *const u16,
            lpFreeBytesAvailableToCaller: *mut u64,
            lpTotalNumberOfBytes: *mut u64,
            lpTotalNumberOfFreeBytes: *mut u64,
        ) -> i32;
    }
    let mut wide: Vec<u16> = path.as_os_str().encode_wide().collect();
    wide.push(0);
    let mut free = 0u64;
    let ok = unsafe {
        GetDiskFreeSpaceExW(
            wide.as_ptr(),
            &mut free,
            std::ptr::null_mut(),
            std::ptr::null_mut(),
        )
    };
    (ok != 0).then_some(free)
}

#[cfg(not(windows))]
fn available_disk_bytes(_path: &Path) -> Option<u64> {
    None
}

fn ensure_disk_space(path: &Path, required: u64) -> Result<()> {
    let margin = 256 * 1024 * 1024;
    let need = required.saturating_add(margin);
    if let Some(free) = available_disk_bytes(path) {
        if free < need {
            return Err(anyhow!(
                "磁盘空间不足：更新需要约 {:.1} MiB（含预留），{} 当前可用 {:.1} MiB",
                need as f64 / 1_048_576.0,
                path.display(),
                free as f64 / 1_048_576.0
            ));
        }
    }
    Ok(())
}

// ---------------------------------------------------------------- 落盘 ----

/// 流式写入 `.part` 临时文件，成功后才原子改名为正式文件。
///
/// 分卷单卷可达 1.9GB，禁止整体读入内存；失败时删除临时文件，已存在的旧正式文件不受影响。
fn persist_stream<R: Read>(source: &mut R, asset: &UpdateAsset, dir: &Path) -> Result<u64> {
    persist_stream_at(source, asset, dir, 0)
}

/// FAM-13：`offset > 0` 表示续传，追加写已有 `.part` 并按总长度校验。
fn persist_stream_at<R: Read>(
    source: &mut R,
    asset: &UpdateAsset,
    dir: &Path,
    offset: u64,
) -> Result<u64> {
    let target = dir.join(&asset.name);
    let temp = dir.join(format!("{}.part", asset.name));
    let written = write_temp_at(source, asset, &temp, offset).and_then(|bytes| {
        fs::rename(&temp, &target)
            .with_context(|| format!("原子改名 {} 失败", target.display()))?;
        Ok(bytes)
    });
    if written.is_err() {
        let _ = fs::remove_file(&temp);
    }
    written
}

fn write_temp_at<R: Read>(
    source: &mut R,
    asset: &UpdateAsset,
    temp: &Path,
    offset: u64,
) -> Result<u64> {
    let mut file = if offset > 0 {
        fs::OpenOptions::new()
            .write(true)
            .append(true)
            .open(temp)
            .with_context(|| format!("打开续传临时文件 {} 失败", temp.display()))?
    } else {
        File::create(temp).with_context(|| format!("创建临时文件 {} 失败", temp.display()))?
    };
    let mut written: u64 = offset;
    let mut buffer = [0u8; STREAM_CHUNK];
    loop {
        let read = source.read(&mut buffer).context("读取下载流失败")?;
        if read == 0 {
            break;
        }
        file.write_all(&buffer[..read])
            .with_context(|| format!("写入 {} 失败", temp.display()))?;
        written += read as u64;
    }
    file.flush()
        .with_context(|| format!("刷新 {} 失败", temp.display()))?;
    file.sync_all()
        .with_context(|| format!("同步 {} 失败", temp.display()))?;
    drop(file);
    if asset.size > 0 && written != asset.size {
        return Err(anyhow!(
            "{} 字节数不符：期望 {}，实际 {}",
            asset.name,
            asset.size,
            written
        ));
    }
    Ok(written)
}

fn download_asset(
    http: &reqwest::blocking::Client,
    asset: &UpdateAsset,
    dir: &Path,
) -> Result<u64> {
    let temp = dir.join(format!("{}.part", asset.name));
    let existing = fs::metadata(&temp).map(|meta| meta.len()).unwrap_or(0);
    let can_resume = existing > 0 && (asset.size == 0 || existing < asset.size);
    let mut request = http.get(&asset.url);
    if can_resume {
        request = request.header(reqwest::header::RANGE, format!("bytes={existing}-"));
    }
    let mut response = request
        .send()
        .with_context(|| format!("下载 {} 失败", asset.name))?
        .error_for_status()
        .with_context(|| format!("下载 {} 返回错误状态", asset.name))?;
    if can_resume && response.status() == reqwest::StatusCode::PARTIAL_CONTENT {
        return persist_stream_at(&mut response, asset, dir, existing);
    }
    // 服务端忽略 Range（200）或本来就没得续：整包重下，避免把整包追加到旧分片后面。
    if can_resume {
        let _ = fs::remove_file(&temp);
    }
    persist_stream(&mut response, asset, dir)
}

fn is_managed_asset_name(name: &str) -> bool {
    name == SUMS_NAME
        || name == SUMS_SIG_NAME
        || name.starts_with(DATA_PREFIX)
        || (name.starts_with("Subtitle-Flash-Setup-") && name.ends_with(".exe"))
        || name.ends_with(".part")
}

/// 版本目录只保留本次完整资产集：清掉陈旧分卷、旧版本 Setup 与残留 `.part`。
///
/// NSIS 安装段按 `$EXEDIR\Subtitle-Flash-Data.7z.*` 通配复制同目录全部分卷，
/// 版本目录里多一个旧卷号就会让 7z 解压失败，所以下载前必须先按资产集裁剪。
fn prune_stale_assets(dir: &Path, assets: &[UpdateAsset]) -> Result<()> {
    let keep: HashSet<&str> = assets
        .iter()
        .map(|a| a.name.as_str())
        .chain(std::iter::once(SUMS_SIG_NAME))
        .collect();
    for entry in
        fs::read_dir(dir).with_context(|| format!("读取更新目录 {} 失败", dir.display()))?
    {
        let entry = entry.with_context(|| format!("读取更新目录 {} 失败", dir.display()))?;
        let name = entry.file_name().to_string_lossy().to_string();
        if !is_managed_asset_name(&name) || keep.contains(name.as_str()) {
            continue;
        }
        let path = entry.path();
        if path.is_file() {
            fs::remove_file(&path)
                .with_context(|| format!("清理陈旧更新文件 {} 失败", path.display()))?;
        }
    }
    Ok(())
}

fn hash_file(path: &Path) -> Result<String> {
    let mut file = File::open(path).with_context(|| format!("读取 {} 失败", path.display()))?;
    let mut hasher = Sha256::new();
    let mut buffer = [0u8; STREAM_CHUNK];
    loop {
        let read = file
            .read(&mut buffer)
            .with_context(|| format!("读取 {} 失败", path.display()))?;
        if read == 0 {
            break;
        }
        hasher.update(&buffer[..read]);
    }
    Ok(hex::encode(hasher.finalize()))
}

fn parse_sums(text: &str) -> Result<HashMap<String, String>> {
    let mut map = HashMap::new();
    let mut entries = 0usize;
    for (index, raw) in text.lines().enumerate() {
        let line = raw.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        let mut fields = line.split_whitespace();
        let hash = fields.next().unwrap_or_default();
        let name = fields.next().unwrap_or_default().trim_start_matches('*');
        if hash.len() != 64 || !hash.bytes().all(|b| b.is_ascii_hexdigit()) {
            return Err(anyhow!("{SUMS_NAME} 第 {} 行哈希格式非法", index + 1));
        }
        if name.is_empty() {
            return Err(anyhow!("{SUMS_NAME} 第 {} 行缺少文件名", index + 1));
        }
        if let Some(previous) = map.insert(name.to_string(), hash.to_ascii_lowercase()) {
            if !previous.eq_ignore_ascii_case(hash) {
                return Err(anyhow!("{SUMS_NAME} 对 {name} 给出多个不同哈希"));
            }
        }
        entries += 1;
    }
    if entries == 0 {
        return Err(anyhow!("{SUMS_NAME} 为空或格式不符"));
    }
    Ok(map)
}

/// FAM-07：校验 SHA256SUMS 的 SSH Ed25519 分离签名；失败即拒绝安装。
fn verify_sums_signature(dir: &Path) -> Result<()> {
    let allowed = dir.join("allowed_signers");
    fs::write(&allowed, format!("{RELEASE_ALLOWED_SIGNER}\n"))
        .context("写入更新信任根失败")?;
    let sums = fs::File::open(dir.join(SUMS_NAME)).context("打开 SHA256SUMS 失败")?;
    let sig = dir.join(SUMS_SIG_NAME);
    if !sig.is_file() {
        return Err(anyhow!("缺少 {SUMS_SIG_NAME}，拒绝未签名更新"));
    }
    let output = std::process::Command::new("ssh-keygen.exe")
        .args(["-Y", "verify", "-f"])
        .arg(&allowed)
        .args(["-I", RELEASE_SIGNER_ID, "-n", "family-release", "-s"])
        .arg(&sig)
        .arg("-")
        .stdin(std::process::Stdio::from(sums))
        .output()
        .context("启动签名校验失败")?;
    if !output.status.success() {
        return Err(anyhow!(
            "SHA256SUMS 签名验证失败，拒绝安装: {}",
            String::from_utf8_lossy(&output.stderr).trim()
        ));
    }
    Ok(())
}

/// 按 SHA256SUMS 逐文件校验 Setup 与全部分卷：清单缺项、文件缺失、字节数不符、
/// 哈希不符、清单含资产集外文件，任一命中即失败（调用方不得启动安装器）。
fn verify_asset_set(dir: &Path, assets: &[UpdateAsset]) -> Result<usize> {
    verify_sums_signature(dir)?;
    verify_asset_set_hashes(dir, assets)
}

fn verify_asset_set_hashes(dir: &Path, assets: &[UpdateAsset]) -> Result<usize> {
    let sums_path = dir.join(SUMS_NAME);
    let text = fs::read_to_string(&sums_path)
        .with_context(|| format!("读取 {} 失败", sums_path.display()))?;
    let sums = parse_sums(&text)?;

    let mut verified = 0usize;
    for asset in assets.iter().filter(|a| a.kind != AssetKind::Sums) {
        let expected = sums
            .get(&asset.name)
            .ok_or_else(|| anyhow!("{SUMS_NAME} 未列出 {}", asset.name))?;
        let path = dir.join(&asset.name);
        let meta = fs::metadata(&path).map_err(|_| anyhow!("下载文件缺失：{}", asset.name))?;
        if !meta.is_file() {
            return Err(anyhow!("下载路径不是文件：{}", asset.name));
        }
        if asset.size > 0 && meta.len() != asset.size {
            return Err(anyhow!(
                "{} 字节数不符：期望 {}，实际 {}",
                asset.name,
                asset.size,
                meta.len()
            ));
        }
        let actual = hash_file(&path)?;
        if !actual.eq_ignore_ascii_case(expected) {
            return Err(anyhow!(
                "{} SHA256 不匹配：期望 {expected}，实际 {actual}",
                asset.name
            ));
        }
        verified += 1;
    }

    for name in sums.keys() {
        if !assets.iter().any(|a| &a.name == name) {
            return Err(anyhow!("{SUMS_NAME} 含资产集外文件 {name}"));
        }
    }
    Ok(verified)
}

const UPDATE_HELPER: &str = r#"
$ErrorActionPreference='Stop'
$installer=$env:FAMILY_INSTALLER
$appDir=$env:FAMILY_APP_DIR
$result=$env:FAMILY_UPDATE_RESULT
$exe=$env:FAMILY_APP_EXE
$health=$env:FAMILY_HEALTH_URL
$stamp=Get-Date -Format 'yyyyMMdd-HHmmss'
$backup=Join-Path $env:LOCALAPPDATA "Subtitle-Flash\updates\backup-$stamp"
New-Item -ItemType Directory -Path $backup -Force | Out-Null
if (Test-Path (Join-Path $appDir 'app')) {
  Copy-Item (Join-Path $appDir 'app') (Join-Path $backup 'app') -Recurse -Force
}
if (Test-Path $result) { Remove-Item $result -Force }
$ok=$false
try {
  $p=Start-Process -FilePath $installer -ArgumentList '/S','/RELAUNCH' -PassThru -Wait
  if (Test-Path $result) {
    try { $j=Get-Content -LiteralPath $result -Raw | ConvertFrom-Json; $ok=[bool]$j.success } catch { $ok=$false }
  }
} catch { $ok=$false }
$healthy=$false
if ($ok) {
  if ($health) {
    for ($i=0; $i -lt 30; $i++) {
      try {
        $r=Invoke-WebRequest -UseBasicParsing -Uri $health -TimeoutSec 2
        if ($r.StatusCode -eq 200) { $healthy=$true; break }
      } catch {}
      Start-Sleep -Seconds 1
    }
  } else {
    Start-Sleep -Seconds 3
    $healthy = [bool](Get-Process -Name 'Subtitle-Flash' -ErrorAction SilentlyContinue)
  }
}
if (-not ($ok -and $healthy)) {
  if (Test-Path (Join-Path $backup 'app')) {
    if (Test-Path (Join-Path $appDir 'app')) { Remove-Item (Join-Path $appDir 'app') -Recurse -Force }
    Copy-Item (Join-Path $backup 'app') (Join-Path $appDir 'app') -Recurse -Force
  }
  if (Test-Path $exe) { Start-Process -FilePath $exe | Out-Null }
  exit 1
}
exit 0
"#;

fn write_update_helper(dir: &Path) -> Result<PathBuf> {
    fs::create_dir_all(dir)?;
    let path = dir.join("family_update.ps1");
    fs::write(&path, UPDATE_HELPER)?;
    Ok(path)
}

/// 下载完整资产集 → 逐文件校验 → 发事件 → 启动安装器 → 有序退出。
///
/// 前端只提供版本号；安装时重新获取可信 Release，绝不使用前端展示的资产列表。
fn install_blocking(app: &AppHandle, requested_version: &str) -> Result<()> {
    let plan = plan_release(&fetch_latest_release()?)?;
    validate_install_target(&plan.version, &plan.assets)?;
    if requested_version != plan.version {
        return Err(anyhow!(
            "请求版本 {} 与可信 Release 计划版本 {} 不一致",
            requested_version,
            plan.version
        ));
    }
    let dir = updates_dir(&plan.version);
    fs::create_dir_all(&dir).with_context(|| format!("创建更新目录 {} 失败", dir.display()))?;
    prune_stale_assets(&dir, &plan.assets)?;
    ensure_disk_space(&dir, plan.total_bytes)?;
    let http = client(
        DOWNLOAD_TIMEOUT,
        ASSET_HOSTS.iter().map(|host| (*host).to_string()).collect(),
    )?;

    let total = plan.assets.len();
    let announced: u64 = plan.assets.iter().map(|a| a.size).sum();
    let mut done: u64 = 0;
    for (index, asset) in plan.assets.iter().enumerate() {
        emit_progress(
            app,
            "download",
            &format!("正在下载 {}（{}/{}）", asset.name, index + 1, total),
            None,
        );
        let written = download_asset(&http, asset, &dir)?;
        done += written;
        let ratio = if announced > 0 {
            Some((done as f64 / announced as f64).clamp(0.0, 1.0))
        } else {
            None
        };
        emit_progress(app, "download", &format!("已下载 {}", asset.name), ratio);
    }
    let written = download_asset(&http, &plan.signature, &dir)?;
    done += written;
    emit_progress(
        app,
        "download",
        &format!("已下载 {}", plan.signature.name),
        if announced + plan.signature.size > 0 {
            Some((done as f64 / (announced + plan.signature.size) as f64).clamp(0.0, 1.0))
        } else {
            None
        },
    );

    emit_progress(
        app,
        "verify",
        &format!("正在按 {SUMS_NAME} 校验安装包与全部分卷…"),
        None,
    );
    let verified = verify_asset_set(&dir, &plan.assets)?;
    emit_progress(
        app,
        "verify",
        &format!("SHA256 校验通过（{verified} 个文件）"),
        None,
    );

    let setup = dir.join(setup_name(&plan.version));
    emit_progress(
        app,
        "install",
        "安装包与数据分卷已就绪，正在启动安装程序…",
        None,
    );
    let _ = app.emit(
        "update-installing",
        serde_json::json!({
            "version": plan.version,
            "message": "应用即将关闭，安装程序将自动完成更新并重新启动本应用。",
        }),
    );
    let helper = write_update_helper(&dir)?;
    let exe = std::env::current_exe().context("无法定位当前程序")?;
    let app_dir = exe
        .parent()
        .ok_or_else(|| anyhow!("无法定位安装目录"))?
        .to_path_buf();
    let port = app
        .try_state::<std::sync::Arc<crate::StartupStore>>()
        .and_then(|state| state.0.lock().ok().map(|guard| guard.port))
        .unwrap_or(0);
    let health = if port > 0 {
        format!("http://127.0.0.1:{port}/api/config")
    } else {
        String::new()
    };
    let result_file = dir.join(format!("installer-result-{}.json", plan.version));
    let mut cmd = std::process::Command::new("powershell.exe");
    cmd.arg("-NoProfile")
        .arg("-NonInteractive")
        .arg("-ExecutionPolicy")
        .arg("Bypass")
        .arg("-File")
        .arg(&helper)
        .env("FAMILY_INSTALLER", &setup)
        .env("FAMILY_APP_DIR", &app_dir)
        .env("FAMILY_UPDATE_RESULT", &result_file)
        .env("FAMILY_APP_EXE", &exe)
        .env("FAMILY_HEALTH_URL", &health);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const DETACHED_PROCESS: u32 = 0x0000_0008;
        const CREATE_NEW_PROCESS_GROUP: u32 = 0x0000_0200;
        cmd.creation_flags(DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP);
    }
    cmd.spawn().context("启动更新助手失败")?;

    // 事件已发出、安装器已独立存活；将死的应用无法完成第 7 步，交给安装器。
    std::process::exit(0);
}

#[tauri::command]
pub async fn install_update(app: AppHandle, version: String) -> Result<(), String> {
    emit_progress(&app, "download", "正在准备下载完整安装集…", None);
    let handle = app.clone();
    tauri::async_runtime::spawn_blocking(move || install_blocking(&handle, &version))
        .await
        .map_err(|e| format!("更新任务异常：{e}"))?
        .map_err(|e| format!("{e:#}"))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sha256_hex(bytes: &[u8]) -> String {
        hex::encode(Sha256::digest(bytes))
    }

    fn temp_dir(label: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "subtitle-flash-updater-{label}-{}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn release(tag: &str, names: &[&str]) -> GhRelease {
        let mut all: Vec<&str> = names.iter().copied().collect();
        if !all.contains(&SUMS_SIG_NAME) {
            all.push(SUMS_SIG_NAME);
        }
        let assets: Vec<String> = all
            .iter()
            .map(|name| {
                format!(
                    r#"{{"name":"{name}","browser_download_url":"https://github.com/example/repo/{name}","size":10}}"#
                )
            })
            .collect();
        let json = format!(
            r#"{{"tag_name":"{tag}","body":"notes","assets":[{}]}}"#,
            assets.join(",")
        );
        serde_json::from_str(&json).unwrap()
    }

    fn sums_text(entries: &[(&str, &str)]) -> String {
        entries
            .iter()
            .map(|(name, hash)| format!("{hash}  {name}\n"))
            .collect()
    }

    fn asset(name: &str, kind: AssetKind) -> UpdateAsset {
        UpdateAsset {
            name: name.to_string(),
            url: format!("https://github.com/example/repo/{name}"),
            size: 0,
            kind,
        }
    }

    #[test]
    fn installer_args_are_silent_and_relaunch() {
        assert_eq!(installer_args(), vec!["/S", "/RELAUNCH"]);
    }

    #[test]
    fn asset_name_is_single_full_installer() {
        assert_eq!(setup_name("0.2.0"), "Subtitle-Flash-Setup-v0.2.0.exe");
        assert_eq!(volume_name(1), "Subtitle-Flash-Data.7z.001");
        assert!(!ASSET_TEMPLATE.contains(".zip"));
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

    #[test]
    fn updates_dir_is_version_scoped() {
        let root = PathBuf::from(r"C:\Users\demo\AppData\Local\Subtitle-Flash\updates");
        assert_eq!(updates_dir_with(&root, "0.2.0"), root.join("0.2.0"));
    }

    #[test]
    fn plan_accepts_complete_asset_set_and_ignores_other_assets() {
        let plan = plan_release(&release(
            "v0.2.0",
            &[
                "app-v0.2.0.zip",
                "Subtitle-Flash-Data.7z.002",
                "Subtitle-Flash-Setup-v0.2.0.exe.sha256",
                "Subtitle-Flash-Setup-v0.2.0.exe",
                "SHA256SUMS",
                "Subtitle-Flash-Data.7z.001",
                "Subtitle-Flash-Data.7z.003",
            ],
        ))
        .unwrap();
        assert_eq!(plan.version, "0.2.0");
        assert_eq!(plan.assets.len(), 5); // 清单 + Setup + 三卷，zip/.sha256 被忽略
        assert_eq!(plan.assets[0].name, SUMS_NAME);
        assert_eq!(plan.assets[0].kind, AssetKind::Sums);
        assert_eq!(plan.assets[1].name, "Subtitle-Flash-Setup-v0.2.0.exe");
        assert_eq!(plan.assets[1].kind, AssetKind::Setup);
        assert_eq!(plan.assets[2].name, "Subtitle-Flash-Data.7z.001");
        assert_eq!(plan.assets[4].name, "Subtitle-Flash-Data.7z.003");
        assert_eq!(plan.total_bytes, 50);
        assert!(plan.assets.iter().all(|a| !a.name.ends_with(".zip")));
    }

    #[test]
    fn plan_rejects_missing_setup() {
        let release = release(
            "v0.2.0",
            &[
                "Subtitle-Flash-Data.7z.001",
                "Subtitle-Flash-Data.7z.002",
                SUMS_NAME,
            ],
        );
        assert!(plan_release(&release).is_err());
    }

    #[test]
    fn plan_rejects_missing_first_volume() {
        let release = release(
            "v0.2.0",
            &[
                "Subtitle-Flash-Setup-v0.2.0.exe",
                "Subtitle-Flash-Data.7z.002",
                "Subtitle-Flash-Data.7z.003",
                SUMS_NAME,
            ],
        );
        assert!(plan_release(&release).is_err());
    }

    #[test]
    fn plan_rejects_discontinuous_volumes() {
        let release = release(
            "v0.2.0",
            &[
                "Subtitle-Flash-Setup-v0.2.0.exe",
                "Subtitle-Flash-Data.7z.001",
                "Subtitle-Flash-Data.7z.003",
                SUMS_NAME,
            ],
        );
        assert!(plan_release(&release).is_err());
    }

    #[test]
    fn plan_rejects_missing_checksums() {
        let release = release(
            "v0.2.0",
            &[
                "Subtitle-Flash-Setup-v0.2.0.exe",
                "Subtitle-Flash-Data.7z.001",
                "Subtitle-Flash-Data.7z.002",
            ],
        );
        assert!(plan_release(&release).is_err());
    }

    #[test]
    fn plan_rejects_duplicate_setup_or_bad_tag() {
        let duplicate = release(
            "v0.2.0",
            &[
                "Subtitle-Flash-Setup-v0.2.0.exe",
                "Subtitle-Flash-Setup-v0.2.0.exe",
                "Subtitle-Flash-Data.7z.001",
                SUMS_NAME,
            ],
        );
        assert!(plan_release(&duplicate).is_err());

        let bad_tag = release(
            "vlatest",
            &[
                "Subtitle-Flash-Setup-vlatest.exe",
                "Subtitle-Flash-Data.7z.001",
                SUMS_NAME,
            ],
        );
        assert!(plan_release(&bad_tag).is_err());
    }

    #[test]
    fn install_target_rejects_traversal_and_extra_executables() {
        let valid = vec![
            asset(SUMS_NAME, AssetKind::Sums),
            asset("Subtitle-Flash-Setup-v0.2.0.exe", AssetKind::Setup),
            asset("Subtitle-Flash-Data.7z.001", AssetKind::Data),
        ];
        assert!(validate_install_target("../../evil", &valid).is_err());
        assert!(validate_install_target("0.2.0", &valid).is_ok());

        let mut extra = valid.clone();
        extra.push(asset("Other-App.exe", AssetKind::Setup));
        assert!(validate_install_target("0.2.0", &extra).is_err());
    }

    #[test]
    fn validate_set_rejects_unknown_assets_and_non_https_urls() {
        let valid = vec![
            asset(SUMS_NAME, AssetKind::Sums),
            asset("Subtitle-Flash-Setup-v0.2.0.exe", AssetKind::Setup),
            asset("Subtitle-Flash-Data.7z.001", AssetKind::Data),
            asset("Subtitle-Flash-Data.7z.002", AssetKind::Data),
        ];
        assert!(validate_set("0.2.0", &valid).is_ok());

        // 资产集外文件名一律拒绝：说明文件、增量 zip、旧版本 Setup
        for unknown in [
            "notes.txt",
            "app-v0.2.0.zip",
            "Subtitle-Flash-Setup-v0.1.0.exe",
        ] {
            let mut payload = valid.clone();
            payload.push(UpdateAsset {
                name: unknown.to_string(),
                url: format!("https://example.invalid/{unknown}"),
                size: 0,
                kind: AssetKind::Data,
            });
            assert!(validate_set("0.2.0", &payload).is_err(), "{unknown}");
            assert!(
                validate_install_target("0.2.0", &payload).is_err(),
                "{unknown}"
            );
        }

        // 非 https（明文 http / file / ftp）下载源一律拒绝，Setup 与分卷都要覆盖
        for bad in [
            "http://example.invalid/setup.exe",
            "file:///C:/tmp/setup.exe",
            "ftp://example.invalid/x",
        ] {
            for index in [1usize, 2usize] {
                let mut payload = valid.clone();
                payload[index].url = bad.to_string();
                assert!(validate_set("0.2.0", &payload).is_err(), "{bad}");
                assert!(validate_install_target("0.2.0", &payload).is_err(), "{bad}");
            }
        }

        // Release 侧的 browser_download_url 走同一判定
        let release: GhRelease = serde_json::from_str(
            r#"{"tag_name":"v0.2.0","assets":[
                {"name":"Subtitle-Flash-Setup-v0.2.0.exe","browser_download_url":"http://example.invalid/setup.exe","size":1},
                {"name":"Subtitle-Flash-Data.7z.001","browser_download_url":"http://example.invalid/001","size":1},
                {"name":"SHA256SUMS","browser_download_url":"http://example.invalid/sums","size":1}
            ]}"#,
        )
        .unwrap();
        assert!(plan_release(&release).is_err());
    }

    #[test]
    fn validate_set_rejects_kind_name_mismatches() {
        let mut valid = vec![
            asset(SUMS_NAME, AssetKind::Sums),
            asset("Subtitle-Flash-Setup-v0.2.0.exe", AssetKind::Setup),
            asset("Subtitle-Flash-Data.7z.001", AssetKind::Data),
        ];
        assert!(validate_set("0.2.0", &valid).is_ok());

        // Setup 被标为 Sums、数据分卷被标为 Sums、清单被标为 Setup，均直接失败。
        for (index, wrong_kind) in [
            (1, AssetKind::Sums),
            (2, AssetKind::Sums),
            (0, AssetKind::Setup),
        ] {
            let mut payload = valid.clone();
            payload[index].kind = wrong_kind;
            assert!(validate_set("0.2.0", &payload).is_err(), "index={index}");
        }
        valid[1].kind = AssetKind::Data;
        assert!(validate_set("0.2.0", &valid).is_err());
    }

    #[test]
    fn validate_set_enforces_https_host_and_url_allowlist() {
        let valid = vec![
            asset(SUMS_NAME, AssetKind::Sums),
            asset("Subtitle-Flash-Setup-v0.2.0.exe", AssetKind::Setup),
            asset("Subtitle-Flash-Data.7z.001", AssetKind::Data),
        ];
        for bad in [
            "https://evil.example/setup.exe",
            "https://127.0.0.1/setup.exe",
            "https://[::1]/setup.exe",
            "https://user:pass@github.com/setup.exe",
            "https://github.com:444/setup.exe",
            "http://github.com/setup.exe",
        ] {
            let mut payload = valid.clone();
            payload[1].url = bad.to_string();
            assert!(validate_set("0.2.0", &payload).is_err(), "{bad}");
        }

        for host in ASSET_HOSTS {
            let mut payload = valid.clone();
            payload[1].url = format!("https://{host}/example/repo/setup.exe");
            assert!(validate_set("0.2.0", &payload).is_ok(), "{host}");
        }
        assert_eq!(api_release_url().unwrap().host_str(), Some(API_HOST));
    }

    #[test]
    fn verifies_real_signature_when_fixture_present() {
        let Ok(dir) = std::env::var("SUBTITLE_TEST_SIG_DIR") else {
            return;
        };
        verify_sums_signature(Path::new(&dir)).expect("真实签名应通过校验");
    }

    #[test]
    fn checksums_require_every_asset_and_matching_hash() {
        let dir = temp_dir("sums");
        let setup = asset("Subtitle-Flash-Setup-v0.2.0.exe", AssetKind::Setup);
        let vol1 = asset("Subtitle-Flash-Data.7z.001", AssetKind::Data);
        let vol2 = asset("Subtitle-Flash-Data.7z.002", AssetKind::Data);
        let assets = vec![
            asset(SUMS_NAME, AssetKind::Sums),
            setup.clone(),
            vol1.clone(),
            vol2.clone(),
        ];

        fs::write(dir.join(&setup.name), b"setup-bytes").unwrap();
        fs::write(dir.join(&vol1.name), b"volume-one").unwrap();
        fs::write(dir.join(&vol2.name), b"volume-two").unwrap();
        fs::write(
            dir.join(SUMS_NAME),
            sums_text(&[
                (&setup.name, &sha256_hex(b"setup-bytes")),
                (&vol1.name, &sha256_hex(b"volume-one")),
                (&vol2.name, &sha256_hex(b"volume-two")),
            ]),
        )
        .unwrap();
        assert_eq!(verify_asset_set_hashes(&dir, &assets).unwrap(), 3);

        // 清单漏掉 002：缺项即失败，不得启动安装器
        fs::write(
            dir.join(SUMS_NAME),
            sums_text(&[
                (&setup.name, &sha256_hex(b"setup-bytes")),
                (&vol1.name, &sha256_hex(b"volume-one")),
            ]),
        )
        .unwrap();
        assert!(verify_asset_set(&dir, &assets).is_err());

        // 哈希不符
        let wrong = "0".repeat(64);
        fs::write(
            dir.join(SUMS_NAME),
            sums_text(&[
                (&setup.name, &sha256_hex(b"setup-bytes")),
                (&vol1.name, &wrong),
                (&vol2.name, &sha256_hex(b"volume-two")),
            ]),
        )
        .unwrap();
        assert!(verify_asset_set(&dir, &assets).is_err());

        // 文件缺失（清单仍列 001/002）
        fs::remove_file(dir.join(&vol2.name)).unwrap();
        fs::write(
            dir.join(SUMS_NAME),
            sums_text(&[
                (&setup.name, &sha256_hex(b"setup-bytes")),
                (&vol1.name, &sha256_hex(b"volume-one")),
                (&vol2.name, &sha256_hex(b"volume-two")),
            ]),
        )
        .unwrap();
        assert!(verify_asset_set(&dir, &assets).is_err());
        fs::write(dir.join(&vol2.name), b"volume-two").unwrap();

        // 字节数不符
        let mut sized = assets.clone();
        sized[1].size = 9999;
        assert!(verify_asset_set(&dir, &sized).is_err());

        // 清单含资产集外文件
        fs::write(
            dir.join(SUMS_NAME),
            sums_text(&[
                (&setup.name, &sha256_hex(b"setup-bytes")),
                (&vol1.name, &sha256_hex(b"volume-one")),
                (&vol2.name, &sha256_hex(b"volume-two")),
                ("notes.txt", &sha256_hex(b"nope")),
            ]),
        )
        .unwrap();
        assert!(verify_asset_set(&dir, &assets).is_err());

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn persist_stream_writes_temp_then_renames() {
        let dir = temp_dir("stream");
        let target = asset("Subtitle-Flash-Data.7z.001", AssetKind::Data);
        let payload = vec![7u8; STREAM_CHUNK * 3 + 5];
        let mut cursor = std::io::Cursor::new(payload.clone());
        let written = persist_stream(&mut cursor, &target, &dir).unwrap();
        assert_eq!(written, payload.len() as u64);
        assert!(dir.join(&target.name).is_file());
        assert!(!dir.join(format!("{}.part", target.name)).exists());
        assert_eq!(fs::read(dir.join(&target.name)).unwrap(), payload);

        // 大小不符：拒绝、删临时文件、旧正式文件不被破坏
        let mut bad = target.clone();
        bad.size = 1000;
        let mut short = std::io::Cursor::new(vec![1u8; 10]);
        assert!(persist_stream(&mut short, &bad, &dir).is_err());
        assert!(!dir.join(format!("{}.part", bad.name)).exists());
        assert_eq!(fs::read(dir.join(&bad.name)).unwrap(), payload);

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn stale_version_assets_are_pruned_before_download() {
        let dir = temp_dir("prune");
        let assets = vec![
            asset(SUMS_NAME, AssetKind::Sums),
            asset("Subtitle-Flash-Setup-v0.2.0.exe", AssetKind::Setup),
            asset("Subtitle-Flash-Data.7z.001", AssetKind::Data),
            asset("Subtitle-Flash-Data.7z.002", AssetKind::Data),
        ];
        for name in [
            "Subtitle-Flash-Data.7z.001",
            "Subtitle-Flash-Data.7z.002",
            "Subtitle-Flash-Data.7z.003",
            "Subtitle-Flash-Setup-v0.1.0.exe",
            "Subtitle-Flash-Data.7z.001.part",
            "notes.txt",
        ] {
            fs::write(dir.join(name), b"x").unwrap();
        }
        prune_stale_assets(&dir, &assets).unwrap();

        assert!(dir.join("Subtitle-Flash-Data.7z.001").is_file());
        assert!(dir.join("Subtitle-Flash-Data.7z.002").is_file());
        assert!(!dir.join("Subtitle-Flash-Data.7z.003").exists());
        assert!(!dir.join("Subtitle-Flash-Setup-v0.1.0.exe").exists());
        assert!(!dir.join("Subtitle-Flash-Data.7z.001.part").exists());
        assert!(dir.join("notes.txt").is_file());

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn family_api_base_candidate_stays_https_only() {
        assert_eq!(
            family_base_candidate(" https://mirror.example/family/ "),
            Some("https://mirror.example/family".to_string())
        );
        assert!(family_base_candidate("http://mirror.example").is_none());
        assert!(family_base_candidate("https://127.0.0.1").is_none());
        assert!(family_base_candidate("https://mirror.example:8443").is_none());
        assert!(family_base_candidate("https://user:pw@mirror.example").is_none());
        assert!(family_base_candidate("https://x/../y").is_none());
    }

    #[test]
    fn resume_appends_to_existing_part_and_verifies_total_size() {
        let dir = std::env::temp_dir().join(format!("subtitle-resume-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let asset = UpdateAsset {
            name: "Subtitle-Flash-Data.7z.001".into(),
            url: "https://example.test/data".into(),
            size: 6,
            kind: AssetKind::Data,
        };
        fs::write(dir.join(format!("{}.part", asset.name)), b"abc").unwrap();
        let written = persist_stream_at(&mut std::io::Cursor::new(b"def"), &asset, &dir, 3).unwrap();
        assert_eq!(written, 6);
        assert_eq!(
            fs::read(dir.join(&asset.name)).unwrap(),
            b"abcdef".to_vec()
        );
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn disk_space_precheck_rejects_impossible_request() {
        let dir = std::env::temp_dir().join(format!("subtitle-space-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        assert!(ensure_disk_space(&dir, 1).is_ok());
        let error = ensure_disk_space(&dir, u64::MAX).unwrap_err().to_string();
        assert!(error.contains("磁盘空间不足"), "{error}");
        let _ = fs::remove_dir_all(&dir);
    }
}
