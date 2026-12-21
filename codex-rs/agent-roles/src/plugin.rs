//! Package-owned role definitions retained with the loaded plugin revision.

use crate::AgentRoleConfig;
use crate::parse_agent_role_file_contents;
use cap_fs_ext::DirExt;
use cap_fs_ext::FollowSymlinks;
use cap_fs_ext::OpenOptionsFollowExt;
use cap_std::fs::Dir;
use cap_std::fs::OpenOptions;
use codex_config::loader::resolve_relative_paths_in_config_toml;
use codex_utils_absolute_path::AbsolutePathBuf;
use std::ffi::OsStr;
use std::io;
use std::io::Read;
use std::path::Component;
use std::path::Path;
use toml::Value;

#[derive(Debug, Clone, PartialEq)]
pub struct PluginAgentRole {
    /// Canonical plugin@marketplace identity supplied by the host.
    pub plugin_id: String,
    pub name: String,
    pub declaration: AgentRoleConfig,
    pub layer: Value,
}

pub async fn load_plugin_agent_roles(
    plugin_id: &str,
    root: &AbsolutePathBuf,
    directory: &AbsolutePathBuf,
) -> Vec<PluginAgentRole> {
    let path = directory.to_path_buf();
    let root = root.to_path_buf();
    let id = plugin_id.to_owned();
    let result = tokio::task::spawn_blocking(move || read_roles(&id, &root, &path))
        .await
        .map_err(io::Error::other)
        .and_then(|roles| roles);
    match result {
        Ok(roles) => roles,
        Err(error) => {
            tracing::warn!(directory = %directory.display(), %error, "ignoring plugin agents directory");
            Vec::new()
        }
    }
}

fn read_roles(plugin_id: &str, root: &Path, directory: &Path) -> io::Result<Vec<PluginAgentRole>> {
    let relative = directory.strip_prefix(root).map_err(io::Error::other)?;
    if relative.as_os_str().is_empty() {
        return Err(io::Error::other("expected a directory within the package"));
    }
    // The store supplies the active package root. Bind every subsequent open
    // (including enumeration) to a directory handle beneath that root.
    let mut dir = Dir::open_ambient_dir(root, cap_std::ambient_authority())?;
    for part in relative.components() {
        let Component::Normal(name) = part else {
            return Err(io::Error::other("expected a directory within the package"));
        };
        dir = dir.open_dir_nofollow(name)?;
    }
    let mut roles = Vec::new();
    for entry in dir.entries()? {
        let entry = match entry {
            Ok(entry) => entry,
            Err(error) => {
                tracing::warn!(%error, "ignoring unreadable plugin agent directory entry");
                continue;
            }
        };
        let name = entry.file_name();
        if !entry.file_type().is_ok_and(|kind| kind.is_file())
            || Path::new(&name).extension() != Some(OsStr::new("toml"))
        {
            continue;
        }
        let path = directory.join(&name);
        match read_role(plugin_id, &dir, &name, directory, &path) {
            Ok(role) => roles.push(role),
            Err(error) => {
                tracing::warn!(path = %path.display(), %error, "ignoring invalid plugin agent role")
            }
        }
    }
    Ok(roles)
}

fn read_role(
    plugin_id: &str,
    dir: &Dir,
    name: &OsStr,
    directory: &Path,
    path: &Path,
) -> io::Result<PluginAgentRole> {
    let mut options = OpenOptions::new();
    options.read(true).follow(FollowSymlinks::No);
    #[cfg(unix)]
    cap_std::fs::OpenOptionsExt::custom_flags(&mut options, libc::O_NONBLOCK | libc::O_NOCTTY);
    let mut file = dir.open_with(name, &options)?;
    if !file.metadata()?.is_file() {
        return Err(io::Error::other("expected a regular agent role file"));
    }
    let mut contents = String::new();
    file.read_to_string(&mut contents)?;
    let parsed = parse_agent_role_file_contents(&contents, path, directory, None)?;
    if parsed.description.is_none()
        || !parsed
            .role_name
            .bytes()
            .all(|ch| ch.is_ascii_alphanumeric() || matches!(ch, b'-' | b'_'))
    {
        return Err(io::Error::other(
            "plugin role needs a description and a name containing only ASCII letters, digits, hyphens or underscores",
        ));
    }
    Ok(PluginAgentRole {
        plugin_id: plugin_id.to_owned(),
        name: parsed.role_name,
        declaration: AgentRoleConfig {
            description: parsed.description,
            config_file: Some(path.to_path_buf()),
            nickname_candidates: parsed.nickname_candidates,
        },
        layer: resolve_relative_paths_in_config_toml(parsed.config, directory)?,
    })
}
