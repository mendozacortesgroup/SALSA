"""setup_project.sh and the shared project layout.

Everything runs inside pytest's tmp_path with HOME and RC_FILE redirected, so
the real ~/.bashrc and the real Projects/ directory are never touched.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_manager import make_salsa, project, run_manager  # noqa: E402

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


# ----------------------------------------------------------- setup_project.sh
def setup_project(checkout, *args, salsa_dir=None):
    env = {"PYTHON": sys.executable}
    if salsa_dir is not None:
        env["SALSA_DIR"] = str(salsa_dir)
    return run(["bash", str(checkout / "setup_project.sh"), *args], env)


def test_setup_project_copies_uspex_template_from_path_with_spaces(tmp_path):
    checkout = copy_checkout(tmp_path / "my salsa")
    r = setup_project(checkout, "-n", "demo", "-U", str(checkout / "3. USPEX_setup" / "DefaultUSPEXinput"),
                      salsa_dir=checkout)
    assert r.returncode == 0, r.stderr
    inputs = checkout / "Projects" / "demo" / "USPEX" / "inputs"
    assert (inputs / "INPUT.txt").read_text() == "template\n"
    assert (inputs / "Specific" / "INCAR_1").exists()


def test_setup_project_missing_uspex_dir_fails_without_creating_project(tmp_path):
    checkout = copy_checkout(tmp_path / "salsa")
    r = setup_project(checkout, "-n", "demo", "-U", str(tmp_path / "nope"), salsa_dir=checkout)
    assert r.returncode == 1
    assert "does not exist" in r.stderr
    assert not (checkout / "Projects" / "demo").exists()


def test_setup_project_existing_project_exits_2(tmp_path):
    checkout = copy_checkout(tmp_path / "salsa")
    assert setup_project(checkout, "demo", salsa_dir=checkout).returncode == 0
    r = setup_project(checkout, "demo", salsa_dir=checkout)
    assert r.returncode == 2
    assert "already exists" in r.stderr


def test_setup_project_requires_a_name(tmp_path):
    checkout = copy_checkout(tmp_path / "salsa")
    r = setup_project(checkout, salsa_dir=checkout)
    assert r.returncode == 1
    r = setup_project(checkout, "-U", salsa_dir=checkout)
    assert r.returncode == 1


def test_setup_project_without_salsa_dir_uses_its_own_checkout(tmp_path):
    checkout = copy_checkout(tmp_path / "salsa")
    r = setup_project(checkout, "demo")
    assert r.returncode == 0, r.stderr
    assert (checkout / "Projects" / "demo" / "template_inventory.csv").exists()


def test_setup_project_rejects_a_bad_salsa_dir(tmp_path):
    checkout = copy_checkout(tmp_path / "salsa")
    r = setup_project(checkout, "demo", salsa_dir=tmp_path / "elsewhere")
    assert r.returncode == 1
    assert "not a SALSA checkout" in r.stderr


# ------------------------------------------------------------ project layout
def tree(root):
    return sorted(str(p.relative_to(root)) + ("/" if p.is_dir() else "")
                  for p in root.rglob("*"))


EXPECTED_TREE = sorted([
    "Approximation_result/", "CRYSTAL/", "CRYSTAL/inputs/", "USPEX/", "USPEX/inputs/",
    "inventory.csv", "log", "substitution_result/", "template_inventory.csv",
])


def test_template_inventory_is_header_only():
    lines = (REPO / "data" / "template_inventory.csv").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert lines[0].startswith("index,compound_name,")


def test_layout_identical_from_manager_and_setup_project(tmp_path):
    salsa = make_salsa(tmp_path)  # stub stages; only project creation matters here
    r1 = run_manager(salsa, "interactive\n1\nn\nn\nn\n")
    assert r1.returncode == 0
    r2 = run_manager(salsa, args=["--new-project", "cli"])
    assert r2.returncode == 0
    env = dict(os.environ, SALSA_DIR=str(salsa), PYTHON=sys.executable)
    r3 = subprocess.run(["bash", str(salsa / "setup_project.sh"), "-n", "script"], env=env,
                        capture_output=True, text=True)
    assert r3.returncode == 0, r3.stderr
    header = (REPO / "data" / "template_inventory.csv").read_text(encoding="utf-8")
    for name in ["interactive", "cli", "script"]:
        p = project(salsa, name)
        assert tree(p) == EXPECTED_TREE, name
        assert (p / "inventory.csv").read_text() == header
        assert (p / "template_inventory.csv").read_text() == header
        assert (p / "log").read_text().startswith(f"SALSA project log for {name}\n")


def test_setup_project_output_is_short(tmp_path):
    checkout = copy_checkout(tmp_path / "salsa")
    r = setup_project(checkout, "demo", salsa_dir=checkout)
    assert r.returncode == 0, r.stderr
    assert len(r.stdout.splitlines()) <= 5, r.stdout
    assert "Project created at" in r.stdout
    banner = (REPO / "banner.txt").read_text()
    assert banner.strip() and banner.splitlines()[3] not in r.stdout
    assert banner in (checkout / "Projects" / "demo" / "log").read_text()
