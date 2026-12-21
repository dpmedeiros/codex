mod agent_role_config;
mod discovery;
mod loader;
mod plugin;

pub use plugin::PluginAgentRole;
pub use plugin::load_plugin_agent_roles;

pub use agent_role_config::AgentRoleConfig;
pub use agent_role_config::ResolvedAgentRoleFile;
pub use agent_role_config::parse_agent_role_file_contents;
pub use loader::load_agent_roles;
