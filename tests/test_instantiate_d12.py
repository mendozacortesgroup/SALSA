"""Tests for 4. CRYSTAL_setup/CRYSTAL_Scripts/instantiate_D12.py.

The reference decks in fixtures/d12/*_deck_geometry.d12 are the geometry
blocks of real CRYSTAL OPT decks that ran for the convex-hull study, and
fixtures/d12/*.cif the structures CRYSTAL produced from them (see
fixtures/PROVENANCE.txt). The CIFs are post-optimization, so they are compared
with the decks with StructureMatcher's default tolerances, and with the
generated geometry blocks with tight tolerances.
"""

import importlib.util
import re
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from ase.io import read, write
from ase.spacegroup import crystal

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "4. CRYSTAL_setup" / "CRYSTAL_Scripts" / "instantiate_D12.py"
TEMPLATE = REPO / "4. CRYSTAL_setup" / "DefaultCRYSTALinput" / "Step1_SP" / "template_d12.txt"
BASIS = REPO / "4. CRYSTAL_setup" / "DefaultBasisSetsCRYSTAL"
FIX = Path(__file__).resolve().parent / "fixtures" / "d12"

pymatgen = pytest.importorskip("pymatgen.core")
from pymatgen.analysis.structure_matcher import StructureMatcher  # noqa: E402
from pymatgen.io.ase import AseAtomsAdaptor  # noqa: E402


def load_module():
    spec = importlib.util.spec_from_file_location("instantiate_D12", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


m = load_module()

# (fixture name, crystal family CRYSTAL uses for the parameter line)
CASES = [
    ("AgBr_mp-23231_sg225", "cubic"),                 # rocksalt AgBr, Fm-3m
    ("Ag3SBr_mp-36600_sg42", "orthorhombic"),         # Fdd2, F-centred
    ("Ag2Se_mp-568936_sg19", "orthorhombic"),         # P2_12_12_1
    ("O8Ti4", "tetragonal"),                          # I4_1/amd: two origin choices
    ("Ag1Cl2", "tetragonal"),                         # I4/mmm
    ("CuCl_mp-1184046_sg186", "hexagonal"),           # P6_3mc
    ("Ag2Br3_mp-862982_sg167", "hexagonal"),          # R-3c on hexagonal axes
    ("Ag2S_acanthite-cod1544685_sg14", "monoclinic"),  # P2_1/c
    ("PbCl4_mp-570355_sg15", "monoclinic"),           # C2/c
    ("Ag2Br4", "triclinic"),                          # P-1
    ("Ag4Br2S", "triclinic"),                         # P1 target compound
]
N_PARAMS = {"cubic": 1, "tetragonal": 2, "hexagonal": 2, "orthorhombic": 3,
            "monoclinic": 4, "triclinic": 6}

TIGHT = StructureMatcher(ltol=0.005, stol=0.01, angle_tol=0.1, scale=False)
DEFAULT = StructureMatcher()


def to_pmg(atoms):
    return AseAtomsAdaptor.get_structure(atoms)


def generated_block(cif, capsys=None):
    atoms = read(str(cif))
    geometry = m.describe_structure(atoms, input_file=str(cif))
    _, numbers = m.compile_basis_set(geometry.unique_symbols, str(BASIS))
    return atoms, geometry, m.format_geometry_block(geometry, numbers)


def test_import_does_not_parse_argv(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["pytest", "--definitely-not-an-option"])
    load_module()  # would raise SystemExit if argv were parsed at import


@pytest.mark.parametrize("name,family", CASES)
def test_geometry_block_reproduces_cif(name, family):
    cif = FIX / "{}.cif".format(name)
    atoms, geometry, text = generated_block(cif)
    sg, params, sites = m.parse_geometry_block(text.splitlines())
    assert m.crystal_family(sg) == family
    assert len(params) == N_PARAMS[family]
    expanded = m.geometry_to_atoms(sg, params, sites)
    assert len(expanded) == len(atoms)
    assert sorted(expanded.get_chemical_symbols()) == sorted(atoms.get_chemical_symbols())
    assert TIGHT.fit(to_pmg(atoms), to_pmg(expanded))
    # the CIF's own cell parameters are the ones written
    np.testing.assert_allclose(params, m.independent_cell_parameters(sg, atoms.cell.cellpar()),
                               rtol=1e-7)


@pytest.mark.parametrize("name,family", CASES)
def test_geometry_block_matches_reference_deck(name, family):
    _, geometry, text = generated_block(FIX / "{}.cif".format(name))
    sg, params, sites = m.parse_geometry_block(text.splitlines())
    dsg, dparams, dsites = m.read_d12_geometry(FIX / "{}_deck_geometry.d12".format(name))
    assert sg == dsg
    assert len(params) == len(dparams)
    # same elements on the same number of symmetry-unique sites
    assert sorted(z for z, _ in dsites) == sorted(
        z for z, _ in m.parse_geometry_block(text.splitlines())[2])
    ours = m.geometry_to_atoms(sg, params, sites)
    deck = m.geometry_to_atoms(dsg, dparams, dsites)
    assert len(ours) == len(deck)
    assert DEFAULT.fit(to_pmg(ours), to_pmg(deck))
    if family != "triclinic":  # a triclinic cell has no unique setting
        # Sorted: the CIF writer may list a and b in the other order where the
        # space group allows it (Fmm2 here); the geometry is the same.
        lengths = sorted(params[:N_PARAMS[family] if family != "monoclinic" else 3])
        dlengths = sorted(dparams[:N_PARAMS[family] if family != "monoclinic" else 3])
        np.testing.assert_allclose(lengths, dlengths, rtol=0.05)


def test_rocksalt_agbr_has_one_ag_and_one_br():
    _, _, text = generated_block(FIX / "AgBr_mp-23231_sg225.cif")
    lines = text.splitlines()
    assert lines[0] == "225"
    assert len(lines[1].split()) == 1
    assert lines[2] == "2"
    numbers = sorted(int(l.split()[0]) for l in lines[3:])
    assert numbers == [35, 247]  # Br, and Ag with its ECP basis (200 + 47)


def test_two_origin_group_written_in_crystal_default_origin():
    # Anatase-like TiO2 written in origin choice 1 must come out in origin
    # choice 2 (CRYSTAL's IFSO=0 default) and still describe the same crystal.
    atoms = crystal(["Ti", "O"], [(0, 0, 0), (0, 0, 0.2083)], spacegroup=141, setting=1,
                    cellpar=[3.78, 3.78, 9.51, 90, 90, 90])
    geometry = m.describe_structure(atoms)
    assert geometry.sg_number == 141
    expanded = m.geometry_to_atoms(141, geometry.parameters,
                                   [(22 if s == "Ti" else 8, x) for s, x in geometry.sites])
    assert len(expanded) == len(atoms) == 12
    assert TIGHT.fit(to_pmg(atoms), to_pmg(expanded))
    ti = [x for s, x in geometry.sites if s == "Ti"][0]
    # origin choice 2 puts Ti at 0,3/4,1/8 (or an equivalent position)
    assert min(abs(ti[2] - v) for v in (0.125, 0.375, 0.625, 0.875)) < 1e-6


def test_rhombohedral_axes_converted_to_hexagonal(tmp_path):
    pytest.importorskip("spglib")
    hexa = read(str(FIX / "Ag2Br3_mp-862982_sg167.cif"))
    rhomb = crystal(hexa.get_chemical_symbols()[:1] + ["Br"],
                    [(0.0, 0.0, 0.0), (0.3, 0.2, 0.25)], spacegroup=167, setting=2,
                    cellpar=[7.0, 7.0, 7.0, 55, 55, 55])
    geometry = m.describe_structure(rhomb)
    assert geometry.sg_number == 167
    assert len(geometry.parameters) == 2
    sites = [(47 if s == "Ag" else 35, x) for s, x in geometry.sites]
    expanded = m.geometry_to_atoms(167, geometry.parameters, sites)
    assert TIGHT.fit(to_pmg(rhomb), to_pmg(expanded))


def test_nonstandard_monoclinic_setting_is_standardized():
    pytest.importorskip("spglib")
    atoms = read(str(FIX / "Ag2S_acanthite-cod1544685_sg14.cif"))
    # swap b and c: unique axis c, which CRYSTAL does not assume for '14'
    swapped = atoms.copy()
    cell = atoms.cell.array
    swapped.set_cell(cell[[0, 2, 1]], scale_atoms=False)
    swapped.set_scaled_positions(atoms.get_scaled_positions()[:, [0, 2, 1]])
    swapped.info["spacegroup"] = atoms.info["spacegroup"]
    geometry = m.describe_structure(swapped)
    assert geometry.sg_number == 14
    a, b, c, alpha, beta, gamma = geometry.cellpar
    assert abs(alpha - 90) < 1e-3 and abs(gamma - 90) < 1e-3
    sites = [(47 if s == "Ag" else 16, x) for s, x in geometry.sites]
    expanded = m.geometry_to_atoms(14, geometry.parameters, sites)
    assert DEFAULT.fit(to_pmg(atoms), to_pmg(expanded))


def test_wrong_space_group_falls_back_to_p1():
    atoms = read(str(FIX / "AgBr_mp-23231_sg225.cif"))
    geometry = m.describe_structure(atoms, sg_number=229)  # body centring is not a symmetry
    assert geometry.sg_number == 1
    assert len(geometry.sites) == len(atoms)
    sites = [(47 if s == "Ag" else 35, x) for s, x in geometry.sites]
    expanded = m.geometry_to_atoms(1, geometry.parameters, sites)
    assert TIGHT.fit(to_pmg(atoms), to_pmg(expanded))


def test_full_deck_has_one_basis_block_per_element(tmp_path):
    out = tmp_path / "Ag4Br2S.d12"
    m.instantiate_D12(str(FIX / "Ag4Br2S.cif"), str(out), str(TEMPLATE), "Ag4Br2S_test", str(BASIS))
    text = out.read_text()
    assert "GEOMETRY_INPUT_BLOCK" not in text and "BASIS_SET_BLOCK" not in text
    assert text.startswith("Ag4Br2S_test\nCRYSTAL\n0 0 0\n1\n")
    lines = text.splitlines()
    end = lines.index("END")
    basis = lines[end + 1:lines.index("99 0")]
    headers = []
    for path in (BASIS / "CRYSTAL_basis_set_47_ECP", BASIS / "CRYSTAL_basis_set_35",
                 BASIS / "CRYSTAL_basis_set_16"):
        first = path.read_text().splitlines()[0]
        headers.append(first)
    for header in headers:
        assert basis.count(header) == 1, header
    atom_numbers = [int(l.split()[0]) for l in lines[6:end]]
    assert sorted(atom_numbers) == [16, 35, 35, 247, 247, 247, 247]
    assert re.search(r"SHRINK\n 0 \s*\d+\n", text)


def test_missing_basis_set_is_an_error(tmp_path):
    empty = tmp_path / "basis"
    empty.mkdir()
    (empty / "CRYSTAL_basis_set_35").write_text((BASIS / "CRYSTAL_basis_set_35").read_text())
    with pytest.raises(m.D12Error):
        m.instantiate_D12(str(FIX / "AgBr_mp-23231_sg225.cif"), str(tmp_path / "x.d12"),
                          str(TEMPLATE), "x", str(empty))
    assert not (tmp_path / "x.d12").exists()


def test_cli_success_and_failure(tmp_path):
    out = tmp_path / "dir with space" / "AgBr.d12"
    out.parent.mkdir()
    ok = subprocess.run([sys.executable, str(SCRIPT), "-f", str(FIX / "AgBr_mp-23231_sg225.cif"),
                         "-of", str(out), "-tf", str(TEMPLATE), "-bs", str(BASIS), "-t", "AgBr"],
                        capture_output=True, text=True)
    assert ok.returncode == 0, ok.stderr
    assert out.read_text().startswith("AgBr\nCRYSTAL\n0 0 0\n225\n")
    bad = subprocess.run([sys.executable, str(SCRIPT), "-f", str(tmp_path / "missing.cif"),
                          "-tf", str(TEMPLATE), "-bs", str(BASIS)], capture_output=True, text=True)
    assert bad.returncode != 0


def test_reference_decks_expand_like_crystal():
    # Atom counts CRYSTAL printed for these decks ("ATOMS IN THE UNIT CELL",
    # primitive cell) confirm the space-group setting used to expand them.
    crystal_counts = {"O8Ti4": 12, "AgBr_mp-23231_sg225": 2, "Ag2Br3_mp-862982_sg167": 10,
                      "Ag3SBr_mp-36600_sg42": 10, "PbCl4_mp-570355_sg15": 10}
    centring = {"P": 1, "A": 2, "B": 2, "C": 2, "I": 2, "R": 3, "F": 4}
    for name, n_primitive in crystal_counts.items():
        sg, params, sites = m.read_d12_geometry(FIX / "{}_deck_geometry.d12".format(name))
        atoms = m.geometry_to_atoms(sg, params, sites)
        lattice = m.crystal_spacegroup(sg).symbol[0]
        assert len(atoms) / centring[lattice] == n_primitive, name
