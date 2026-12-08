"""Cloudflare Global API key as an alternative to a scoped API token, and the
Windows Python discovery order."""
import pytest

from zcode_gateway import generator as gen
from zcode_gateway.generator import GeneratorManager

KEY = "0123456789abcdef0123456789abcdef01234"          # 37 hex
TOKEN = "A" * 40


@pytest.fixture
def mgr(tmp_path):
    return GeneratorManager(tmp_path, data_dir=tmp_path)


def test_global_key_needs_email_and_valid_format(mgr):
    assert "37 hex" in mgr.set_cf_credentials(global_key="nothex", email="a@b.co")
    assert "email" in mgr.set_cf_credentials(global_key=KEY, email="")
    assert mgr.set_cf_credentials(token=TOKEN, global_key=KEY, email="a@b.co")  # not both
    assert mgr.set_cf_credentials(global_key=KEY.upper(), email="me@example.com") == ""
    assert mgr._cf_auth_headers() == {"X-Auth-Email": "me@example.com", "X-Auth-Key": KEY}
    env = mgr._cf_env()
    assert env["CLOUDFLARE_API_KEY"] == KEY and env["CLOUDFLARE_EMAIL"] == "me@example.com"
    assert "CLOUDFLARE_API_TOKEN" not in env


def test_saving_one_kind_removes_the_other(mgr):
    mgr.set_cf_credentials(global_key=KEY, email="me@example.com")
    assert mgr.set_cf_credentials(token=TOKEN) == ""
    assert mgr._cf_auth_headers() == {"Authorization": f"Bearer {TOKEN}"}
    assert "cf_global_key" not in mgr.mail_cfg and "cf_email" not in mgr.mail_cfg
    mgr.set_cf_credentials(global_key=KEY, email="me@example.com")
    assert "cf_api_token" not in mgr.mail_cfg


def test_mail_config_reports_method_without_leaking_the_key(mgr):
    mgr.set_cf_credentials(global_key=KEY, email="me@example.com")
    cfg = mgr.mail_config()
    assert cfg["cf_auth"] == "global" and cfg["cf_global_key_set"] is True
    assert cfg["cf_token_set"] is False and KEY not in str(cfg)
    assert mgr.save_cf_credentials(clear=True)["ok"]
    assert mgr.mail_config()["cf_auth"] == "" and not mgr._cf_has_auth()


def test_python_version_parses_windows_paths_on_any_platform():
    # POSIX pathlib does not split backslashes; these install paths are Windows.
    assert gen._python_version_of(r"C:\p\Python313\python.exe") == (3, 13)
    assert gen._python_version_of(
        r"C:\w\PythonSoftwareFoundation.Python.3.11_qbz\python.exe") == (3, 11)
    assert gen._python_version_of("/usr/bin/python3") == (0, 0)


def test_newest_supported_python_wins_over_lexicographic_order():
    paths = [r"C:\p\Python39\python.exe", r"C:\p\Python313\python.exe",
             r"C:\p\Python312\python.exe", r"C:\p\Python399\python.exe",
             r"C:\w\PythonSoftwareFoundation.Python.3.11_qbz\python.exe"]
    ordered = gen._newest_pythons(paths)
    assert ordered[0].endswith(r"Python313\python.exe")
    # a version above GEN_PYTHON_MAX (no wheels yet) is tried last
    assert ordered[-1].endswith(r"Python399\python.exe")
    assert gen._python_version_of(paths[-1]) == (3, 11)


def test_generator_pins_match_across_installers():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    installer = (root / "install-linux.sh").read_text(encoding="utf-8")
    requirements = (root / "generator" / "requirements.txt").read_text(encoding="utf-8")
    for name, spec in gen.GEN_PIP_SPECS.items():
        if name != "opencv-python":
            assert f"'{spec}'" in installer, spec
        if name != "opencv-python-headless":
            assert spec in requirements.splitlines(), spec
        assert "<" in spec or name == "certifi", f"{name} needs an upper bound"
