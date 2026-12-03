"""Project names: one folder inside Projects/, never a path that escapes it.

A name of '..' used to make "full overwrite" delete the whole SALSA checkout.
Every test here works on a throwaway copy inside pytest's tmp_path.
"""
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_manager import make_salsa, run_manager  # noqa: E402
from test_manager_setup_project import copy_checkout, setup_project  # noqa: E402

REPO = Path(__file__).resolve().parents[1]

spec = importlib.util.spec_from_file_location("salsa_manager", REPO / "SALSA_WorkFlow_Manager.py")
manager = importlib.util.module_from_spec(spec)
spec.loader.exec_module(manager)


@pytest.mark.parametrize("name", ["demo", "paper2023", "my_project", "Ag4Br2S-run.2", "_x", "a+b"])
def test_valid_names(name):
    assert manager.project_name_error(name) is None


@pytest.mark.parametrize("name", ["", ".", "..", "a/b", "../x", "a\\b", "a b", ".hidden", "-x",
                                  "x;rm", "x$y", "a:b", "x" * 101])
def test_invalid_names(name):
    assert manager.project_name_error(name)


def make_tree(tmp_path):
    salsa = tmp_path / "salsa"
    projects = salsa / "Projects"
    (projects / "demo" / "sub").mkdir(parents=True)
    (salsa / "keep.txt").write_text("checkout\n")
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "data.txt").write_text("precious\n")
    (projects / "link").symlink_to(victim, target_is_directory=True)
    return salsa, projects, victim


def test_guard_refuses_anything_but_a_project_folder(tmp_path):
    salsa, projects, victim = make_tree(tmp_path)
    for target in [str(projects / ".."), str(projects / "."), str(projects), str(projects / "link"),
                   str(victim), str(projects / "demo" / "sub"), str(projects / "demo" / ".."),
                   str(projects / "missing")]:
        with pytest.raises(manager.UnsafeDeletion):
            manager.remove_project_dir(str(projects), target)
    assert (salsa / "keep.txt").exists() and (victim / "data.txt").exists()
    assert (projects / "demo" / "sub").is_dir()
    manager.remove_project_dir(str(projects), str(projects / "demo"))
    assert not (projects / "demo").exists()
    assert (projects / "link").is_symlink() and (victim / "data.txt").exists()


@pytest.mark.parametrize("bad", ["..", "."])
def test_full_overwrite_of_dot_names_deletes_nothing(tmp_path, bad):
    salsa = make_salsa(tmp_path)
    (salsa / "Projects" / "demo").mkdir(parents=True)
    # name, 1 = full overwrite, y = confirm; then input ends
    r = run_manager(salsa, f"{bad}\n1\ny\n")
    assert (salsa / "SALSA_WorkFlow_Manager.py").exists(), "the checkout was deleted"
    assert (salsa / "Projects" / "demo").is_dir()
    assert "Invalid project name" in r.stdout
    assert r.returncode == 2


def test_full_overwrite_refuses_a_symlinked_project(tmp_path):
    salsa = make_salsa(tmp_path)
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "data.txt").write_text("precious\n")
    (salsa / "Projects").mkdir()
    (salsa / "Projects" / "linked").symlink_to(victim, target_is_directory=True)
    r = run_manager(salsa, "linked\n1\ny\n")
    assert (victim / "data.txt").exists()
    assert "Nothing was deleted" in r.stdout
    assert r.returncode == 2


@pytest.mark.parametrize("bad", ["..", ".", "a b", "x;y", ".hidden"])
def test_new_project_rejects_bad_names(tmp_path, bad):
    salsa = make_salsa(tmp_path)
    r = run_manager(salsa, args=["--new-project", bad])
    assert r.returncode == 1
    assert "invalid project name" in r.stderr
    projects = salsa / "Projects"
    assert not projects.exists() or list(projects.iterdir()) == []


@pytest.mark.parametrize("bad", ["..", "x;y", "a b", "../escape"])
def test_setup_project_rejects_bad_names(tmp_path, bad):
    checkout = copy_checkout(tmp_path / "salsa")
    r = setup_project(checkout, bad, salsa_dir=checkout)
    assert r.returncode == 1
    assert "invalid project name" in r.stderr
    assert not (checkout / "Projects").exists()
    assert not (tmp_path / "escape").exists()


@pytest.mark.parametrize("bad", ["..", ".", "x;y"])
def test_propagate_rejects_bad_names(tmp_path, bad):
    env = dict(os.environ, SALSA_DIR=str(tmp_path))
    r = subprocess.run([sys.executable, str(REPO / "propagate.py"), "-d", bad], cwd=str(tmp_path),
                       env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode == 2
    assert "invalid project name" in r.stderr
