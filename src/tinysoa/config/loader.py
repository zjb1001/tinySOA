from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Tuple, Union

from tinysoa.config.schema import Config
from tinysoa.core.errors import ValidationError


class ConfigLoader:
    """Multi-source configuration loader.

    Supports loading configuration from:
    - JSON/YAML files
    - Environment variables
    - Direct dictionary injection
    - Merging multiple sources with priority
    """

    ENV_PREFIX = "TINYSOA_"

    # Fields that must be parsed as integers (``0`` must stay ``0``, not
    # ``False``, and hex literals are accepted).
    _ENV_INT_FIELDS = {
        "client": frozenset({"timeout_ms", "retries"}),
        "observability": frozenset({"metrics_port"}),
        "registry": frozenset({"cleanup_interval_s", "heartbeat_timeout_s"}),
        "runtime": frozenset({"thread_pool_size"}),
    }

    def __init__(self):
        self._config: Optional[Config] = None

    @staticmethod
    def _yaml_document_is_empty(text: str) -> bool:
        """Return whether YAML text has no content besides comments/markers."""
        meaningful = [
            line.strip()
            for line in text.splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        return all(line in ("---", "...") for line in meaningful)

    def _read_config_file(self, file_path: Union[str, Path]) -> Dict[str, Any]:
        """Read a JSON/YAML file, normalizing failures to ValidationError."""
        path = Path(file_path)
        if not path.exists():
            raise ValidationError(f"Config file not found: {path}")
        if path.is_dir():
            raise ValidationError(f"Failed to read config file {path}: is a directory")

        if path.suffix not in (".yaml", ".yml", ".json"):
            raise ValidationError(f"Unsupported file format: {path.suffix}")

        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise ValidationError(f"Failed to read config file {path}: {exc}") from exc

        # An empty file is a valid "no config" document; an explicit
        # ``null`` is not a mapping and is rejected below.
        if not text.strip():
            return {}

        if path.suffix in (".yaml", ".yml"):
            try:
                import yaml
            except ImportError as exc:
                raise ValidationError(
                    "PyYAML not installed. Install with: pip install pyyaml"
                ) from exc
            try:
                data = yaml.safe_load(text)
            except yaml.YAMLError as exc:
                raise ValidationError(
                    f"Failed to parse config file {path}: {exc}"
                ) from exc
            if data is None and self._yaml_document_is_empty(text):
                return {}
        else:
            try:
                data = json.loads(text)
            except json.JSONDecodeError as exc:
                raise ValidationError(
                    f"Failed to parse config file {path}: {exc}"
                ) from exc

        if not isinstance(data, Mapping):
            raise ValidationError(
                f"Config file {path} must contain a mapping at the top level"
            )
        return dict(data)

    def load_from_file(self, file_path: Union[str, Path]) -> Config:
        """Load configuration from a JSON or YAML file."""
        data = self._read_config_file(file_path)
        config = Config.from_dict(data)
        config.validate()
        self._config = config
        return config

    def load_from_dict(self, data: Dict[str, Any]) -> Config:
        """Load configuration from a dictionary."""
        config = Config.from_dict(data)
        config.validate()
        self._config = config
        return config

    def load_from_env(self, prefix: str = ENV_PREFIX) -> Dict[str, Any]:
        """Load configuration from environment variables.

        Environment variables are mapped as follows:
        - TINYSOA_RUNTIME_THREAD_POOL_SIZE -> runtime.thread_pool_size
        - TINYSOA_LOGGING_LEVEL -> logging.level
        - etc.

        Returns a partial config dict that can be merged with other sources.
        """
        config_data: Dict[str, Any] = {
            "runtime": {},
            "logging": {},
            "observability": {},
            "network": {},
            "client": {},
            "codec": {},
            "registry": {},
            "eventbus": {},
            "custom": {},
        }

        custom_entries: list[Tuple[Tuple[str, ...], str, str]] = []

        for key, value in os.environ.items():
            if not key.startswith(prefix):
                continue

            # Remove prefix and convert to lowercase
            config_key = key[len(prefix) :].lower()
            parts = config_key.split("_")

            if len(parts) < 2:
                continue

            section = parts[0]
            field = "_".join(parts[1:])

            if section == "eventbus":
                self._apply_eventbus_env(config_data["eventbus"], field, value)
            elif section == "custom":
                path = tuple(field.split("__"))
                if any(not part for part in path):
                    raise ValidationError(
                        f"Environment variable {key} has an empty custom key segment"
                    )
                custom_entries.append((path, key, value))
            elif section in config_data:
                config_data[section][field] = self._parse_env_value(
                    section, field, value
                )

        self._apply_custom_env(config_data["custom"], custom_entries)
        return config_data

    #: EventBus options that must be parsed as integers, not booleans.
    _EVENTBUS_INT_OPTIONS = frozenset(
        {"port", "publisher_port", "max_inflight_publishes"}
    )

    def _apply_eventbus_env(
        self, target: Dict[str, Any], field: str, value: str
    ) -> None:
        """Apply one ``TINYSOA_EVENTBUS_*`` variable to the eventbus section.

        ``OPTIONS__HOST`` maps to ``options.host``; ``BINDINGS`` is a JSON list.
        """
        if field == "bindings":
            try:
                bindings = json.loads(value)
            except json.JSONDecodeError as exc:
                raise ValidationError(
                    "TINYSOA_EVENTBUS_BINDINGS must be a JSON list"
                ) from exc
            if not isinstance(bindings, list):
                raise ValidationError("TINYSOA_EVENTBUS_BINDINGS must be a JSON list")
            target["bindings"] = bindings
            return

        if field.startswith("options__"):
            option = field[len("options__") :]
            if not option:
                raise ValidationError(
                    "TINYSOA_EVENTBUS_OPTIONS__<NAME> requires a name"
                )
            options = target.setdefault("options", {})
            if option in self._EVENTBUS_INT_OPTIONS:
                try:
                    options[option] = int(value, 0)
                except ValueError as exc:
                    raise ValidationError(
                        f"Environment variable for eventbus.options.{option} "
                        f"must be an integer, got {value!r}"
                    ) from exc
            elif option == "is_publisher":
                parsed = self._parse_value(value)
                if not isinstance(parsed, bool):
                    raise ValidationError(
                        "Environment variable for eventbus.options.is_publisher "
                        "must be a boolean"
                    )
                options[option] = parsed
            else:
                options[option] = self._parse_value(value)
            return

        if field == "kind":
            target["kind"] = value.lower()
            return

        raise ValidationError(f"Unsupported eventbus environment field: {field!r}")

    def _apply_custom_env(
        self,
        target: Dict[str, Any],
        entries: list[Tuple[Tuple[str, ...], str, str]],
    ) -> None:
        """Apply collected ``CUSTOM_*`` entries, rejecting key collisions."""
        entries = sorted(entries, key=lambda entry: entry[0])
        for (path, env_name, _), (next_path, next_env, _) in zip(entries, entries[1:]):
            common = min(len(path), len(next_path))
            if path[:common] == next_path[:common]:
                raise ValidationError(
                    f"Conflicting custom environment variables {env_name} "
                    f"and {next_env} for custom.{'.'.join(path[:common])}"
                )

        for path, env_name, value in entries:
            parsed = self._parse_custom_env_value(env_name, path, value)
            node = target
            for part in path[:-1]:
                child = node.setdefault(part, {})
                if not isinstance(child, dict):
                    raise ValidationError(
                        f"Conflicting custom environment variables at "
                        f"custom.{'.'.join(path)}"
                    )
                node = child
            node[path[-1]] = parsed

    def _parse_custom_env_value(
        self, env_name: str, path: Tuple[str, ...], value: str
    ) -> Any:
        """Parse a custom env value as JSON, falling back to scalar rules."""
        try:
            return json.loads(value)
        except json.JSONDecodeError as exc:
            if value.lstrip().startswith(("[", "{")):
                raise ValidationError(
                    f"Environment variable {env_name} for "
                    f"custom.{'.'.join(path)} must be valid JSON: {exc.msg}"
                ) from exc
            return self._parse_value(value)

    def _parse_env_value(self, section: str, field: str, value: str) -> Any:
        """Parse an env value, coercing known numeric fields to ints."""
        if field in self._ENV_INT_FIELDS.get(section, frozenset()):
            try:
                return int(value, 0)
            except ValueError as exc:
                raise ValidationError(
                    f"Environment variable for {section}.{field} "
                    f"must be an integer, got {value!r}"
                ) from exc
        return self._parse_value(value)

    def _parse_value(self, value: str) -> Any:
        """Parse environment variable value to appropriate type."""
        # Try bool
        if value.lower() in ("true", "yes", "1"):
            return True
        if value.lower() in ("false", "no", "0"):
            return False

        # Try int
        try:
            return int(value)
        except ValueError:
            pass

        # Try float
        try:
            return float(value)
        except ValueError:
            pass

        return value

    def merge_configs(
        self, base: Dict[str, Any], override: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Deep merge two dictionaries.

        Args:
            base: Base dictionary
            override: Dictionary with overrides

        Returns:
            Merged dictionary (new instance)
        """
        result = base.copy()

        for key, value in override.items():
            if (
                key in result
                and isinstance(result[key], dict)
                and isinstance(value, dict)
            ):
                result[key] = self.merge_configs(result[key], value)
            else:
                result[key] = value

        return result

    def load(
        self,
        file_path: Optional[Union[str, Path]] = None,
        env_prefix: str = ENV_PREFIX,
        override: Optional[Dict[str, Any]] = None,
    ) -> Config:
        """Load configuration from multiple sources with priority.

        Priority (lowest to highest):
        1. Default values (from schema)
        2. Config file (if provided)
        3. Environment variables
        4. Override dict (if provided)

        Args:
            file_path: Path to config file (optional).  When provided, a
                missing, unreadable or malformed file raises ``ValidationError``.
            env_prefix: Prefix for environment variables
            override: Optional dictionary to override all other sources

        Returns:
            Validated Config object
        """
        # 1. Start with defaults (empty dict will use dataclass defaults)
        config_data: Dict[str, Any] = {}

        # 2. Load from file if provided
        if file_path:
            file_data = self._read_config_file(file_path)
            config_data = self.merge_configs(config_data, file_data)

        # 3. Load from environment
        env_data = self.load_from_env(env_prefix)
        config_data = self.merge_configs(config_data, env_data)

        # 4. Apply overrides
        if override:
            config_data = self.merge_configs(config_data, override)

        # 5. Create and validate Config object
        config = Config.from_dict(config_data)
        config.validate()
        self._config = config
        return config

    def reload(self) -> Config:
        """Reload configuration (for dynamic refresh support)."""
        if self._config is None:
            raise ValidationError("No configuration loaded yet")
        # For now, just return the cached config
        # In a real implementation, this would re-read sources
        return self._config

    @property
    def config(self) -> Optional[Config]:
        """Get the currently loaded configuration."""
        return self._config
