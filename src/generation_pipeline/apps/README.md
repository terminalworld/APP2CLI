# Application Modules

APP2CLI keeps application-specific code separate because each application uses
a different GUI framework, public interface, object model, and observable state.
Each subpackage contains only the trigger inventory, semantic binding,
interface adapter, and observer logic required for that application.
Shared specification, template-construction, agent, and execution logic remains
in the parent `generation_pipeline` package.
