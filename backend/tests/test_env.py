import pytest

from config.env import env_bool, env_list, env_str, load_dotenv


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
