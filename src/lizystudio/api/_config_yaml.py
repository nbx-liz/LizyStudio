"""YAML serialization for workspace config downloads."""

from __future__ import annotations

from typing import Any

import yaml

# YAML treats U+0085, U+2028 and U+2029 as line breaks in plain and single-quoted
# scalars, folding them to spaces on round trip. Double-quote strings that carry
# them so PyYAML escapes them as \N, \L and \P while ordinary text (including
# Japanese) stays in its normal readable style via allow_unicode.
_LINE_SEPARATORS = "\x85\u2028\u2029"


class _ConfigDumper(yaml.SafeDumper):
    pass


def _represent_config_str(
    dumper: yaml.SafeDumper, data: str
) -> yaml.ScalarNode:
    style = '"' if any(ch in data for ch in _LINE_SEPARATORS) else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", data, style=style)


_ConfigDumper.add_representer(str, _represent_config_str)


def dump_config_yaml(config: Any) -> str:
    """Serialize a workspace config while preserving Unicode line separators."""
    return yaml.dump(
        config,
        Dumper=_ConfigDumper,
        default_flow_style=False,
        allow_unicode=True,
    )
