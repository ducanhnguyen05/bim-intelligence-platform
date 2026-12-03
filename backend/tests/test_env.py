import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from config.env import env_bool, env_list, env_str, load_dotenv

BACKEND = Path(__file__).resolve().parents[1]


def settings_in_subprocess(env: dict, expr: str):
    """Evaluate `expr` against config.settings imported in a fresh interpreter with extra environment variables.

    Raises subprocess.CalledProcessError (with stderr) when the settings refuse to load.
    """
    code = f"import json; import config.settings as s; print(json.dumps(eval({expr!r}, vars(s))))"
    out = subprocess.run(  # noqa: S603 - fixed interpreter and code, test-only
        [sys.executable, "-c", code], cwd=BACKEND, env=os.environ | env, capture_output=True, text=True, check=True
    )
    return json.loads(out.stdout)


def test_dotenv_does_not_override_real_environment(tmp_path, monkeypatch):
    f = tmp_path / ".env"
    f.write_text("# comment\nA_SET=from_file\nB_NEW='quoted'\nnot a pair\n")
    monkeypatch.setenv("A_SET", "from_env")
    monkeypatch.delenv("B_NEW", raising=False)
    load_dotenv(f)
    assert env_str("A_SET") == "from_env"
    assert env_str("B_NEW") == "quoted"


def test_missing_required_setting_raises(monkeypatch):
    monkeypatch.delenv("DEFINITELY_UNSET", raising=False)
    with pytest.raises(RuntimeError, match="DEFINITELY_UNSET"):
        env_str("DEFINITELY_UNSET")


def test_bool_and_list_parsing(monkeypatch):
    monkeypatch.setenv("FLAG", "Yes")
    assert env_bool("FLAG", False) is True
    monkeypatch.setenv("FLAG", "maybe")
    with pytest.raises(RuntimeError):
        env_bool("FLAG", False)
    monkeypatch.setenv("HOSTS", " a , b,,c ")
    assert env_list("HOSTS", "") == ["a", "b", "c"]


def test_secret_read_from_file(tmp_path, monkeypatch):
    secret = tmp_path / "secret"
    secret.write_text("s3cret-value\n")
    monkeypatch.delenv("SOME_SECRET", raising=False)
    monkeypatch.setenv("SOME_SECRET_FILE", str(secret))
    assert env_str("SOME_SECRET") == "s3cret-value"  # trailing newline stripped

    monkeypatch.setenv("SOME_SECRET", "also-set")
    with pytest.raises(RuntimeError, match="not both"):
        env_str("SOME_SECRET")
    monkeypatch.delenv("SOME_SECRET")

    secret.write_text("  \n")
    with pytest.raises(RuntimeError, match="empty"):
        env_str("SOME_SECRET")
    monkeypatch.setenv("SOME_SECRET_FILE", str(tmp_path / "missing"))
    with pytest.raises(RuntimeError, match="cannot read"):
        env_str("SOME_SECRET")


def test_prod_settings_from_secret_files(tmp_path):
    key = tmp_path / "key"
    key.write_text("k" * 60 + "\n")
    pw = tmp_path / "pw"
    pw.write_text("db-password\n")
    env = {
        "BIM_ENV": "prod",
        "DJANGO_SECRET_KEY_FILE": str(key),
        "POSTGRES_PASSWORD_FILE": str(pw),
        "DJANGO_CSRF_TRUSTED_ORIGINS": "https://localhost:8443",
        "SECURE_HSTS_SECONDS": "0",
        "STATIC_ROOT": str(tmp_path / "static"),
    }
    env_without = {k: v for k, v in os.environ.items() if k not in {"DJANGO_SECRET_KEY", "POSTGRES_PASSWORD"}}
    code = (
        "import json, config.settings as s; print(json.dumps([s.SECRET_KEY, s.DATABASES['default']['PASSWORD'], "
        "s.SECURE_HSTS_SECONDS, s.SECURE_HSTS_INCLUDE_SUBDOMAINS, str(s.STATIC_ROOT), s.SESSION_COOKIE_SECURE]))"
    )
    out = subprocess.run(  # noqa: S603 - fixed interpreter and code, test-only
        [sys.executable, "-c", code], cwd=BACKEND, env=env_without | env, capture_output=True, text=True, check=True
    )
    assert json.loads(out.stdout) == ["k" * 60, "db-password", 0, False, str(tmp_path / "static"), True]


def test_dotenv_skips_values_provided_as_files(tmp_path, monkeypatch):
    f = tmp_path / ".env"
    f.write_text("FILE_BACKED=from_dotenv\n")
    secret = tmp_path / "secret"
    secret.write_text("from_file")
    monkeypatch.delenv("FILE_BACKED", raising=False)
    monkeypatch.setenv("FILE_BACKED_FILE", str(secret))
    load_dotenv(f)
    assert "FILE_BACKED" not in os.environ
    assert env_str("FILE_BACKED") == "from_file"
