//! Project the session's active plugin packages into its selectable agent roles.

use super::Config;
use codex_config::ConfigLayerSource;
use codex_core_plugins::PluginLoadOutcome;
use codex_exec_server::LOCAL_FS;
use codex_exec_server::ReadFileOptions;
use codex_history::RolloutItem;
use codex_plugin::PluginId;
use codex_protocol::ThreadId;
use codex_protocol::error::CodexErr;
use codex_protocol::protocol::ScopedRoleOrigin;
use codex_utils_absolute_path::AbsolutePathBuf;
use codex_utils_path_uri::PathUri;
use serde::Deserialize;
use std::collections::BTreeMap;
use std::collections::BTreeSet;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ModelOverride {
    model: String,
}

impl Config {
    pub(crate) async fn load_plugin_roles(&mut self, plugins: &PluginLoadOutcome) {
        let active = plugins
            .plugins()
            .iter()
            .filter(|plugin| plugin.is_active() && !plugin.agent_roles.is_empty())
            .collect::<Vec<_>>();
        if active.is_empty() {
            if !self.plugin_agent_roles.is_empty() {
                self.plugin_agent_roles = Default::default();
            }
            return;
        }
        let override_roots = self
            .config_layer_stack
            .layers_high_to_low()
            .filter(|layer| {
                matches!(
                    layer.name,
                    ConfigLayerSource::Project { .. } | ConfigLayerSource::User { .. }
                )
            })
            .filter_map(|layer| layer.config_folder()?.canonicalize().ok())
            .map(|folder| folder.join("plugin-role-models"))
            .collect::<Vec<_>>();
        let mut roles = BTreeMap::new();
        let mut seen = BTreeSet::new();
        for plugin in active {
            let Ok(id) = PluginId::parse(&plugin.config_name) else {
                continue;
            };
            if plugin.plugin_namespace.as_deref() != Some(&id.plugin_name) {
                tracing::warn!(plugin = %plugin.config_name, "ignoring agent roles with mismatched package identity");
                continue;
            }
            for role in plugin.agent_roles.iter() {
                let name = format!("{}:{}", id.plugin_name, role.name);
                if !seen.insert(name.clone()) {
                    tracing::warn!(%name, "ambiguous plugin agent role");
                    roles.remove(&name);
                    continue;
                }
                let mut role = role.clone();
                for root in &override_roots {
                    let path = root
                        .join(&id.plugin_name)
                        .join(format!("{}.toml", role.name));
                    if let Some(model) = read_model_override(&path).await {
                        role.layer["model"] = model.into();
                        break;
                    }
                }
                roles.insert(name, role);
            }
        }
        self.plugin_agent_roles = roles.into();
    }

    pub(crate) fn scoped_role_origin(&self, name: &str) -> Option<ScopedRoleOrigin> {
        name.contains(':')
            .then(|| match self.plugin_agent_roles.get(name) {
                Some(role) => ScopedRoleOrigin::Plugin {
                    id: role.plugin_id.clone(),
                },
                None => ScopedRoleOrigin::Config,
            })
    }

    pub(crate) fn validate_role_for_restore(
        &self,
        thread_id: ThreadId,
        name: Option<&str>,
        history: &[RolloutItem],
    ) -> Result<(), CodexErr> {
        let creation = history.iter().find_map(|item| match item {
            RolloutItem::SessionMeta(line) if line.meta.id == thread_id => Some(&line.meta),
            _ => None,
        });
        let recorded_name = creation.and_then(|meta| meta.agent_role.as_deref());
        let origin = creation.and_then(|meta| meta.scoped_role_origin.as_ref());
        let current = name.and_then(|name| self.scoped_role_origin(name));
        if origin.is_none()
            && !recorded_name.is_some_and(|name| name.contains(':'))
            && current.is_none()
        {
            return Ok(());
        }
        if let Some(name) = name
            && recorded_name == Some(name)
        {
            match (origin, current) {
                (
                    Some(ScopedRoleOrigin::Plugin { id }),
                    Some(ScopedRoleOrigin::Plugin { id: current }),
                ) if *id == current => return Ok(()),
                (None | Some(ScopedRoleOrigin::Config), Some(ScopedRoleOrigin::Config))
                    if self.agent_roles.contains_key(name) =>
                {
                    return Ok(());
                }
                _ => {}
            }
        }
        let role = recorded_name.or(name).unwrap_or("<missing>");
        Err(CodexErr::InvalidRequest(format!(
            "cannot restore role `{role}`: its original owner is unavailable or has changed"
        )))
    }

    pub(crate) fn has_custom_agent_roles(&self) -> bool {
        !self.agent_roles.is_empty() || !self.plugin_agent_roles.is_empty()
    }
}

async fn read_model_override(path: &AbsolutePathBuf) -> Option<String> {
    let contents = match LOCAL_FS
        .read_file_text(
            &PathUri::from_abs_path(path),
            ReadFileOptions {
                follow_symlinks: false,
            },
            None,
        )
        .await
    {
        Ok(contents) => contents,
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => return None,
        Err(error) => {
            tracing::warn!(path = %path.display(), %error, "ignoring unreadable plugin agent model override");
            return None;
        }
    };
    match toml::from_str::<ModelOverride>(&contents) {
        Ok(setting) if !setting.model.trim().is_empty() => Some(setting.model.trim().to_owned()),
        _ => {
            tracing::warn!(path = %path.display(), "plugin agent override must contain only a nonempty model");
            None
        }
    }
}
