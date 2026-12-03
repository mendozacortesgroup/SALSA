"""setup_env.sh: quoting, symlinked rc files, idempotence.

Everything runs inside pytest's tmp_path with HOME and RC_FILE redirected, so
the real ~/.bashrc and the real Projects/ directory are never touched.
"""
import os
import shutil
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def copy_checkout(dest):
    """Minimal SALSA checkout with the real setup scripts and manager."""
    (dest / "data").mkdir(parents=True)
    for name in ["setup_env.sh", "setup_project.sh", "SALSA_WorkFlow_Manager.py", "banner.txt"]:
        shutil.copy(REPO / name, dest / name)
    shutil.copy(REPO / "data" / "template_inventory.csv", dest / "data" / "template_inventory.csv")
    uspex = dest / "3. USPEX_setup" / "DefaultUSPEXinput"
    (uspex / "Specific").mkdir(parents=True)
    (uspex / "INPUT.txt").write_text("template\n")
    (uspex / "Specific" / "INCAR_1").write_text("incar\n")
    return dest


def run(cmd, env_extra=None, **kw):
    env = {k: v for k, v in os.environ.items() if k != "SALSA_DIR"}
    env.update(env_extra or {})
    return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=120, **kw)


# --------------------------------------------------------------- setup_env.sh
def sourced_value(rc, var):
    r = subprocess.run(["bash", "--norc", "-c", f'source "$1"; printf %s "${var}"', "x", str(rc)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout


def test_setup_env_quotes_special_characters_and_keeps_symlink(tmp_path):
    checkout = copy_checkout(tmp_path / "SALSA $HOME `x` \"q\" it's")
    pot = tmp_path / "pot $PATH"
    (pot / "Ag").mkdir(parents=True)
    (pot / "Ag" / "POTCAR").write_text("x\n")
    real_rc = tmp_path / "dotfiles" / "bashrc"
    real_rc.parent.mkdir()
    real_rc.write_text("export KEEP=1\n")
    link = tmp_path / ".bashrc"
    link.symlink_to(real_rc)
    env = {"HOME": str(tmp_path), "RC_FILE": str(link)}

    r1 = run(["bash", str(checkout / "setup_env.sh"), str(pot)], env)
    assert r1.returncode == 0, r1.stderr
    first = real_rc.read_text()
    r2 = run(["bash", str(checkout / "setup_env.sh"), str(pot)], env)
    assert r2.returncode == 0, r2.stderr

    assert link.is_symlink() and link.resolve() == real_rc.resolve()
    assert real_rc.read_text() == first, "second run must not change the file"
    assert first.count("# >>> SALSA environment >>>") == 1
    assert first.startswith("export KEEP=1\n")
    assert sourced_value(link, "SALSA_DIR") == str(checkout)
    assert sourced_value(link, "VASP_PP_PATH") == str(pot)
    assert sourced_value(link, "KEEP") == "1"


def test_setup_env_creates_missing_rc_file(tmp_path):
    checkout = copy_checkout(tmp_path / "salsa")
    rc = tmp_path / "new_rc"
    r = run(["bash", str(checkout / "setup_env.sh")], {"HOME": str(tmp_path), "RC_FILE": str(rc)})
    assert r.returncode == 0, r.stderr
    assert sourced_value(rc, "SALSA_DIR") == str(checkout)


def test_setup_env_print_changes_nothing(tmp_path):
    checkout = copy_checkout(tmp_path / "salsa")
    rc = tmp_path / "rc"
    r = run(["bash", str(checkout / "setup_env.sh"), "--print"], {"HOME": str(tmp_path), "RC_FILE": str(rc)})
    assert r.returncode == 0
    assert "export SALSA_DIR=" in r.stdout
    assert not rc.exists()
