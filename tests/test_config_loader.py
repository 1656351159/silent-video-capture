import json
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import config_loader as cl


def test_missing_default_config_returns_safe_defaults(tmp_path, monkeypatch):
    monkeypatch.setattr(cl, "DEFAULT_CONFIG_PATH", tmp_path / "nonexistent.local.json")
    cfg = cl.load_config(env={})
    assert cfg["host"] == "127.0.0.1"
    assert cfg["port"] == 18765
    assert cfg["primary_root"] == "./output"
    assert cfg["overflow_root"] is None
    assert cfg["forbidden_path_segments"] == []
    assert cfg["cors_origins"] == []
    assert cfg["sink_pattern"] == "virtual|cable|vb-audio|blackhole|uu"
    assert cfg["min_free_gb"] == 5.0
    assert cfg["primary_reserve_gb"] == 3.0
    assert cfg["max_retries"] == 2


def test_precedence_cli_over_env_over_file_over_defaults(tmp_path):
    cfg_file = tmp_path / "custom.local.json"
    cfg_file.write_text(
        json.dumps(
            {
                "port": 19000,
                "primary_root": "/file/primary",
                "overflow_root": "/file/overflow",
                "video_subdir": "file_sub",
                "forbidden_path_segments": ["vault_a"],
                "min_free_gb": 8.0,
            }
        ),
        encoding="utf-8",
    )
    env = {
        "CAPTURE_PORT": "19001",
        "CAPTURE_PRIMARY_ROOT": "/env/primary",
        "CAPTURE_FORBIDDEN_SEGMENTS": "vault_env_1, vault_env_2",
    }
    cli = {
        "port": 19002,
        "video_subdir": None,  # None must NOT clobber file value
    }
    cfg = cl.load_config(config_path=cfg_file, env=env, cli_overrides=cli)
    assert cfg["port"] == 19002
    assert cfg["primary_root"] == "/env/primary"
    assert cfg["overflow_root"] == "/file/overflow"
    assert cfg["video_subdir"] == "file_sub"
    assert cfg["forbidden_path_segments"] == ["vault_env_1", "vault_env_2"]
    assert cfg["min_free_gb"] == 8.0


def test_explicit_missing_config_raises_file_not_found(tmp_path):
    missing = tmp_path / "missing.json"
    with pytest.raises(FileNotFoundError):
        cl.load_config(config_path=missing, env={})

    with pytest.raises(FileNotFoundError):
        cl.load_config(env={"CAPTURE_CONFIG": str(missing)})


def test_malformed_json_raises_value_error(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(ValueError):
        cl.load_config(config_path=bad, env={})

    non_dict = tmp_path / "list.json"
    non_dict.write_text("[1, 2, 3]", encoding="utf-8")
    with pytest.raises(ValueError):
        cl.load_config(config_path=non_dict, env={})


def test_list_env_vars_split_commas_and_strip_whitespace(tmp_path, monkeypatch):
    monkeypatch.setattr(cl, "DEFAULT_CONFIG_PATH", tmp_path / "absent.json")
    cfg = cl.load_config(
        env={
            "CAPTURE_ALLOWED_ROOTS": " /tmp/a , /tmp/b , ",
            "CAPTURE_CORS_ORIGINS": "https://a.example.com, https://b.example.com",
            "CAPTURE_FORBIDDEN_SEGMENTS": " secret_dir , private_notes ",
            "CAPTURE_MIN_FREE_GB": "7.5",
            "CAPTURE_MAX_RETRIES": "4",
        }
    )
    assert cfg["allowed_roots"] == ["/tmp/a", "/tmp/b"]
    assert cfg["cors_origins"] == ["https://a.example.com", "https://b.example.com"]
    assert cfg["forbidden_path_segments"] == ["secret_dir", "private_notes"]
    assert cfg["min_free_gb"] == 7.5
    assert cfg["max_retries"] == 4
