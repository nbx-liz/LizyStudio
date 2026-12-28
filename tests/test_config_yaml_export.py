from __future__ import annotations

import yaml

from lizystudio.api._config_yaml import dump_config_yaml


def test_config_yaml_roundtrips_unicode_line_separators() -> None:
    config = {
        "column\x85name": [
            "a\x85b",
            "c\u2028d",
            "e\u2029f",
        ],
        "日本語": "日本語の説明",
    }
    content = dump_config_yaml(config)
    assert yaml.safe_load(content) == config
    assert "日本語の説明" in content
