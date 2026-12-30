from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from generation_pipeline.config import PipelineConfig
    from generation_pipeline.orchestrator import MigrationPipeline

__all__ = ["MigrationPipeline", "PipelineConfig"]


def __getattr__(name: str) -> Any:
    if name == "PipelineConfig":
        from generation_pipeline.config import PipelineConfig

        return PipelineConfig
    if name == "MigrationPipeline":
        from generation_pipeline.orchestrator import MigrationPipeline

        return MigrationPipeline
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
