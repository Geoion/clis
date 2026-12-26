"""
Configuration manager for CLIS.
"""

import os
import re
from pathlib import Path
from typing import Any, Dict, Optional

import yaml

from clis.config.models import BaseConfig, LLMConfig, SafetyConfig
from clis.config.profiles import LOCAL_PROVIDERS, apply_local_profile, cloud_provider_message
from clis.utils.logger import get_logger
from clis.utils.platform import ensure_dir, get_config_dir, normalize_path

logger = get_logger(__name__)


def _coerce_config_value(current: Any, value: Any) -> Any:
    """Cast a CLI string into the type already stored on the config object."""
    if not isinstance(value, str) or isinstance(current, str):
        return value
    raw = value.strip()
    if isinstance(current, bool):
        return raw.lower() in {"1", "true", "yes", "on"}
    if isinstance(current, int):
        return int(raw)
    if isinstance(current, float):
        return float(raw)
    if isinstance(current, list):
        if raw.startswith("["):
            import json

            parsed = json.loads(raw)
            if not isinstance(parsed, list):
                raise ValueError(f"Expected a list, got {parsed!r}")
            return parsed
        return [part.strip() for part in raw.split(",") if part.strip()]
    if current is None:
        lowered = raw.lower()
        if lowered in {"true", "false"}:
            return lowered == "true"
        if re.fullmatch(r"-?\d+", raw):
            return int(raw)
        try:
            return float(raw)
        except ValueError:
            return raw
    return value


class ConfigManager:
    """Manages CLIS configuration files."""

    def __init__(self, config_dir: Optional[Path] = None):
        """
        Initialize configuration manager.
        
        Args:
            config_dir: Configuration directory (default: ~/.clis/config)
        """
        self.config_dir = config_dir or get_config_dir()
        self.base_config_path = self.config_dir / "base.yaml"
        self.llm_config_path = self.config_dir / "llm.yaml"
        self.safety_config_path = self.config_dir / "safety.yaml"
        
        self._base_config: Optional[BaseConfig] = None
        self._llm_config: Optional[LLMConfig] = None
        self._safety_config: Optional[SafetyConfig] = None

    def config_exists(self) -> bool:
        """
        Check if configuration files exist.
        
        Returns:
            True if all config files exist
        """
        return (
            self.base_config_path.exists()
            and self.llm_config_path.exists()
            and self.safety_config_path.exists()
        )

    def load_base_config(self) -> BaseConfig:
        """
        Load base configuration.
        
        Returns:
            Base configuration object
        """
        if self._base_config is None:
            if not self.base_config_path.exists():
                logger.warning("Base config not found, using defaults")
                self._base_config = BaseConfig()
            else:
                data = self._load_yaml(self.base_config_path)
                # Normalize paths
                if "paths" in data:
                    for key, value in data["paths"].items():
                        data["paths"][key] = normalize_path(value)
                self._base_config = BaseConfig(**data)
        return self._base_config

    def load_llm_config(self) -> LLMConfig:
        """
        Load LLM configuration.
        
        Returns:
            LLM configuration object
        """
        if self._llm_config is None:
            if not self.llm_config_path.exists():
                logger.warning("LLM config not found, using the local Ollama profile")
                config = LLMConfig()
                apply_local_profile(config, "ollama")
                self._llm_config = config
            else:
                data = self._load_yaml(self.llm_config_path)
                provider = str(data.get("provider") or "")
                if provider not in LOCAL_PROVIDERS:
                    raise ValueError(cloud_provider_message(provider or "(missing)"))
                # Expand environment variables in API key
                if "api" in data and "key" in data["api"]:
                    data["api"]["key"] = self._expand_env_vars(data["api"]["key"])
                self._llm_config = LLMConfig(**data)
                if self._llm_config.provider == "strata":
                    from clis.agent.runtime_ctl import align_strata_launch

                    align_strata_launch(self._llm_config)
        return self._llm_config

    def load_safety_config(self) -> SafetyConfig:
        """
        Load safety configuration.
        
        Returns:
            Safety configuration object
        """
        if self._safety_config is None:
            if not self.safety_config_path.exists():
                logger.warning("Safety config not found, using defaults")
                self._safety_config = SafetyConfig()
            else:
                data = self._load_yaml(self.safety_config_path)
                self._safety_config = SafetyConfig(**data)
        return self._safety_config

    def save_base_config(self, config: BaseConfig) -> None:
        """
        Save base configuration.
        
        Args:
            config: Base configuration object
        """
        ensure_dir(self.config_dir)
        self._save_yaml(self.base_config_path, config.model_dump())
        self._base_config = config
        logger.info(f"Saved base config to {self.base_config_path}")

    def save_llm_config(self, config: LLMConfig) -> None:
        """
        Save LLM configuration.
        
        Args:
            config: LLM configuration object
        """
        ensure_dir(self.config_dir)
        self._save_yaml(self.llm_config_path, config.model_dump())
        self._llm_config = config
        logger.info(f"Saved LLM config to {self.llm_config_path}")

    def save_safety_config(self, config: SafetyConfig) -> None:
        """
        Save safety configuration.
        
        Args:
            config: Safety configuration object
        """
        ensure_dir(self.config_dir)
        self._save_yaml(self.safety_config_path, config.model_dump())
        self._safety_config = config
        logger.info(f"Saved safety config to {self.safety_config_path}")

    def create_default_configs(self, overwrite: bool = False) -> None:
        """Create default configuration files from templates."""
        ensure_dir(self.config_dir)

        template_dir = Path(__file__).parent / "templates"

        for template_name in ["base.yaml", "llm.yaml", "safety.yaml"]:
            template_path = template_dir / template_name
            target_path = self.config_dir / template_name

            if overwrite or not target_path.exists():
                content = template_path.read_text(encoding="utf-8")
                target_path.write_text(content, encoding="utf-8")
                logger.info(f"Created config file: {target_path}")

    def initialize(
        self,
        provider: str = "ollama",
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        base_url: Optional[str] = None,
    ) -> None:
        """Write default configs and apply the selected local runtime profile."""
        self.create_default_configs(overwrite=True)
        self._llm_config = None
        config = self.load_llm_config()
        apply_local_profile(config, provider)
        if model:
            config.model.name = model
            config.runtime.model = model
        if provider == "strata":
            from clis.agent.runtime_ctl import align_strata_launch

            align_strata_launch(config)
        if base_url:
            config.api.base_url = base_url
        if api_key:
            config.api.key = api_key
        self.save_llm_config(config)

    def get_config_value(self, key: str) -> Any:
        """
        Get a configuration value by dot-notation key.
        
        Args:
            key: Configuration key (e.g., "output.level", "llm.provider")
            
        Returns:
            Configuration value
        """
        parts = [part for part in key.split(".") if part]
        if not parts:
            raise KeyError(f"Configuration key not found: {key}")

        # Leading "llm." / "safety." selects the file. The rest is the field path.
        if parts[0] == "llm":
            config = self.load_llm_config()
            parts = parts[1:]
        elif parts[0] == "safety":
            config = self.load_safety_config()
            parts = parts[1:]
        elif parts[0] in ("paths", "output", "editor", "language"):
            config = self.load_base_config()
        elif parts[0] in ("provider", "api", "model", "runtime", "retry", "cost", "budget"):
            config = self.load_llm_config()
        else:
            config = self.load_safety_config()

        if not parts:
            raise KeyError(f"Configuration key not found: {key}")

        value: Any = config
        for part in parts:
            if hasattr(value, part):
                value = getattr(value, part)
            else:
                raise KeyError(f"Configuration key not found: {key}")
        
        return value

    def set_config_value(self, key: str, value: Any) -> None:
        """
        Set a configuration value by dot-notation key.
        
        Args:
            key: Configuration key (e.g., "output.level", "llm.provider")
            value: New value
        """
        parts = key.split(".")
        if not parts or any(not part for part in parts):
            raise KeyError(f"Configuration key not found: {key}")

        # Leading "llm." / "safety." selects the file. The rest is the field path.
        if parts[0] == "llm":
            config = self.load_llm_config()
            save_func = self.save_llm_config
            parts = parts[1:]
        elif parts[0] == "safety":
            config = self.load_safety_config()
            save_func = self.save_safety_config
            parts = parts[1:]
        elif parts[0] in ("paths", "output", "editor", "language"):
            config = self.load_base_config()
            save_func = self.save_base_config
        elif parts[0] in ("provider", "api", "model", "runtime", "retry", "cost", "budget"):
            config = self.load_llm_config()
            save_func = self.save_llm_config
        else:
            config = self.load_safety_config()
            save_func = self.save_safety_config

        if not parts:
            raise KeyError(f"Configuration key not found: {key}")

        obj: Any = config
        for part in parts[:-1]:
            if not hasattr(obj, part):
                raise KeyError(f"Configuration key not found: {key}")
            obj = getattr(obj, part)

        leaf = parts[-1]
        if not hasattr(obj, leaf):
            raise KeyError(f"Configuration key not found: {key}")
        current = getattr(obj, leaf)
        setattr(obj, leaf, _coerce_config_value(current, value))
        save_func(config)

    def _load_yaml(self, path: Path) -> Dict[str, Any]:
        """Load YAML file."""
        with open(path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}

    def _save_yaml(self, path: Path, data: Dict[str, Any]) -> None:
        """Save YAML file."""
        with open(path, "w", encoding="utf-8") as f:
            yaml.dump(data, f, default_flow_style=False, allow_unicode=True, sort_keys=False)

    def _expand_env_vars(self, value: Optional[str]) -> Optional[str]:
        """
        Expand environment variables in a string.
        
        Args:
            value: String that may contain ${VAR_NAME} patterns
            
        Returns:
            String with environment variables expanded
        """
        if value is None:
            return None
        
        # Pattern: ${VAR_NAME}
        pattern = r"\$\{([^}]+)\}"
        
        def replace_var(match: re.Match[str]) -> str:
            var_name = match.group(1)
            return os.environ.get(var_name, match.group(0))
        
        return re.sub(pattern, replace_var, value)
