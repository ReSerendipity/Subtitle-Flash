use std::ffi::OsString;
use std::path::PathBuf;

/// 用户级应用目录：`%LOCALAPPDATA%\Subtitle-Flash`。
///
/// 纯函数便于测试：传入 `None` 时回退临时目录（仅在异常环境兜底）。
pub fn local_app_dir_with(base: Option<OsString>) -> PathBuf {
    base.map(PathBuf::from)
        .unwrap_or_else(std::env::temp_dir)
        .join("Subtitle-Flash")
}

/// 当前用户的 `%LOCALAPPDATA%\Subtitle-Flash`。
pub fn local_app_dir() -> PathBuf {
    local_app_dir_with(std::env::var_os("LOCALAPPDATA"))
}

/// 环境变量优先，缺省回退指定目录（空字符串视为未设置）。
pub fn env_path(name: &str, fallback: PathBuf) -> PathBuf {
    match std::env::var_os(name) {
        Some(value) if !value.is_empty() => PathBuf::from(value),
        _ => fallback,
    }
}

/// 模型目录：安装态落 `%LOCALAPPDATA%\Subtitle-Flash\models`，可用 `SUBTITLE_FLASH_MODELS_DIR` 覆盖。
/// 项目权重 `models/Qwen3-*` 不入包，由用户按 docs/MODELS.md 放位。
pub fn models_dir() -> PathBuf {
    env_path(
        "SUBTITLE_FLASH_MODELS_DIR",
        local_app_dir().join("models"),
    )
}

/// 用户数据目录（上传文件等）：`%LOCALAPPDATA%\Subtitle-Flash\data`，可用 `SUBTITLE_FLASH_DATA_DIR` 覆盖。
pub fn data_dir() -> PathBuf {
    env_path("SUBTITLE_FLASH_DATA_DIR", local_app_dir().join("data"))
}

/// 壳日志目录：`%LOCALAPPDATA%\Subtitle-Flash\logs`，可用 `SUBTITLE_FLASH_LOG_DIR` 覆盖。
pub fn log_dir() -> PathBuf {
    env_path("SUBTITLE_FLASH_LOG_DIR", local_app_dir().join("logs"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn local_app_dir_appends_product_folder() {
        let p = local_app_dir_with(Some(OsString::from(r"C:\Users\demo\AppData\Local")));
        assert_eq!(p, PathBuf::from(r"C:\Users\demo\AppData\Local\Subtitle-Flash"));
    }

    #[test]
    fn env_path_falls_back_when_unset_or_empty() {
        let fallback = PathBuf::from(r"C:\fallback");
        assert_eq!(
            env_path("SUBTITLE_FLASH_TEST_PATH_SHOULD_BE_UNSET_XYZ", fallback.clone()),
            fallback
        );
    }

    #[test]
    fn default_dirs_all_live_under_local_app_dir() {
        let base = local_app_dir();
        assert_eq!(
            models_dir(),
            env_path("SUBTITLE_FLASH_MODELS_DIR", base.join("models"))
        );
        assert_eq!(
            data_dir(),
            env_path("SUBTITLE_FLASH_DATA_DIR", base.join("data"))
        );
        assert_eq!(
            log_dir(),
            env_path("SUBTITLE_FLASH_LOG_DIR", base.join("logs"))
        );
    }
}
