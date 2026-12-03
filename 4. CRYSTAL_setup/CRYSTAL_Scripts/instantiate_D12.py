#!/usr/bin/env python3
"""Write a CRYSTAL .d12 input deck from a CIF and a template deck.

The template contains the placeholders CALCULATION_NAME, GEOMETRY_INPUT_BLOCK,
BASIS_SET_BLOCK and K_POINTS_BLOCK (see ../DefaultCRYSTALinput/Step*/).

The geometry block is written for the template's ``0 0 0`` space-group line
(IFLAG=0: space group given by number, IFHR=0: hexagonal axes for rhombohedral
groups, IFSO=0: CRYSTAL's default origin). With that line CRYSTAL interprets a
space-group number in the standard setting of the International Tables, with
three conventions (CRYSTAL17 manual, "Geometry input for crystalline
compounds", notes 4, 8, 11 and 13):

* groups with two origin choices use the SECOND origin choice
  (origin at the inversion centre);
* rhombohedral groups use the hexagonal cell (parameters a, c);
* monoclinic groups use the unique-axis-b setting (parameters a, b, c, beta).

Only the independent cell parameters of the crystal family are printed:
cubic a; tetragonal, trigonal and hexagonal a c; orthorhombic a b c;
monoclinic a b c beta; triclinic a b c alpha beta gamma.

The structure is written in the CIF's own cell whenever that cell is already in
the setting above (possibly after an origin shift). Otherwise it is
transformed to that setting with spglib if spglib is installed, and if that is
impossible it is written in P1 with every atom of the CIF's own cell, which is
always a correct (if slower) description of the same crystal.

Each atom line carries the "conventional" atomic number of the basis set used
for that element (for example 247 for Ag with an effective-core-potential
basis), read from the first line of the basis-set file, because CRYSTAL pairs
atoms and basis sets by that number.

The primary function was inspired by and initially adapted from the CIF2D12
function written by Danny and Marcus; finalized by Sean; corrected for v1.1.
"""

import argparse
import math
import os
import re
import sys

import numpy as np
from ase.io import read
from ase.spacegroup import Spacegroup, crystal

D12_template_keywords = {
    "Title": "CALCULATION_NAME",
    "Reference Geometry": "GEOMETRY_INPUT_BLOCK",
    "Geometry Editing": "GEOMETRY_OPTIMIZATION_BLOCK",
    "Basis Set": "BASIS_SET_BLOCK",
    "k-Points": "K_POINTS_BLOCK",
}

# Space groups with two origin choices in the International Tables. CRYSTAL's
# default (IFSO=0) is the second one, which is ASE's setting=2 for these groups.
TWO_ORIGIN_CHOICE_GROUPS = frozenset({
    48, 50, 59, 68, 70, 85, 86, 88, 125, 126, 129, 130, 133, 134, 137, 138,
    141, 142, 201, 203, 222, 224, 227, 228,
})

# Distance (Angstrom) within which two atoms count as the same site.
DEFAULT_SITE_TOLERANCE = 0.02
# Tolerances for checking that a cell has the metric of its crystal family.
LENGTH_RTOL = 1e-3
ANGLE_TOL = 0.05


class D12Error(RuntimeError):
    """Raised when a deck cannot be written correctly."""


# --------------------------------------------------------------------------- #
# Space-group conventions
# --------------------------------------------------------------------------- #
def crystal_family(sg_number):
    """Return the crystal family CRYSTAL uses to decide the cell parameters."""
    if sg_number <= 2:
        return "triclinic"
    if sg_number <= 15:
        return "monoclinic"
    if sg_number <= 74:
        return "orthorhombic"
    if sg_number <= 142:
        return "tetragonal"
    if sg_number <= 194:
        return "hexagonal"  # trigonal groups (hexagonal axes) included
    return "cubic"


def ase_setting(sg_number):
    """ASE setting number that matches CRYSTAL's default interpretation."""
    return 2 if sg_number in TWO_ORIGIN_CHOICE_GROUPS else 1


def crystal_spacegroup(sg_number):
    return Spacegroup(int(sg_number), setting=ase_setting(int(sg_number)))


def independent_cell_parameters(sg_number, cellpar):
    """The minimal parameter list CRYSTAL reads for this space group."""
    a, b, c, alpha, beta, gamma = cellpar
    family = crystal_family(sg_number)
    if family == "cubic":
        return [a]
    if family in ("tetragonal", "hexagonal"):
        return [a, c]
    if family == "orthorhombic":
        return [a, b, c]
    if family == "monoclinic":
        return [a, b, c, beta]
    return [a, b, c, alpha, beta, gamma]


def full_cell_parameters(sg_number, params):
    """Inverse of independent_cell_parameters."""
    family = crystal_family(sg_number)
    p = [float(x) for x in params]
    expected = {"cubic": 1, "tetragonal": 2, "hexagonal": 2, "orthorhombic": 3,
                "monoclinic": 4, "triclinic": 6}[family]
    if len(p) != expected:
        raise D12Error("space group {} ({}) needs {} cell parameters, got {}"
                       .format(sg_number, family, expected, len(p)))
    if family == "cubic":
        return [p[0], p[0], p[0], 90.0, 90.0, 90.0]
    if family == "tetragonal":
        return [p[0], p[0], p[1], 90.0, 90.0, 90.0]
    if family == "hexagonal":
        return [p[0], p[0], p[1], 90.0, 90.0, 120.0]
    if family == "orthorhombic":
        return [p[0], p[1], p[2], 90.0, 90.0, 90.0]
    if family == "monoclinic":
        return [p[0], p[1], p[2], 90.0, p[3], 90.0]
    return p


def cell_has_family_metric(sg_number, cellpar):
    """True if the cell lengths/angles agree with what the family implies."""
    implied = full_cell_parameters(
        sg_number, independent_cell_parameters(sg_number, cellpar))
    for got, want in zip(cellpar[:3], implied[:3]):
        if abs(got - want) > LENGTH_RTOL * want:
            return False
    for got, want in zip(cellpar[3:], implied[3:]):
        if abs(got - want) > ANGLE_TOL:
            return False
    return True


# --------------------------------------------------------------------------- #
# Symmetry helpers
# --------------------------------------------------------------------------- #
def _frac_distance(cell, f1, f2):
    """Shortest Cartesian distance between fractional points f1 and f2."""
    d = np.asarray(f1, float) - np.asarray(f2, float)
    d -= np.round(d)
    return float(np.linalg.norm(d @ cell))


def _match_index(cell, frac, symbols, point, symbol, tol):
    d = frac - point
    d -= np.round(d)
    dist = np.linalg.norm(d @ cell, axis=1)
    for j in np.argsort(dist):
        if dist[j] > tol:
            return None
        if symbols[j] == symbol:
            return int(j)
    return None


def operations_map_structure(cell, frac, symbols, symops, tol):
    """True if every operation maps the atom set onto itself."""
    for rot, trans in symops:
        images = frac @ rot.T + trans
        for i in range(len(frac)):
            if _match_index(cell, frac, symbols, images[i], symbols[i], tol) is None:
                return False
    return True


def _origin_shift_candidates():
    steps = [0.0, 0.5, 0.25, 0.75, 0.125, 0.375, 0.625, 0.875]
    cands = [np.array([x, y, z]) for x in steps for y in steps for z in steps]
    return cands[1:]  # zero shift is tried separately


def symmetry_unique_sites(cell, frac, symbols, symops, tol):
    """Group atoms into orbits; return one symmetrized representative each.

    Returns a list of (symbol, fractional_position, multiplicity_in_cell).
    The representative is averaged over its site-symmetry images, so atoms on
    special positions sit exactly on them (CRYSTAL otherwise mis-identifies
    special positions, see note 9 of its geometry-input section).
    """
    n = len(frac)
    assigned = np.full(n, False)
    sites = []
    for i in range(n):
        if assigned[i]:
            continue
        x = frac[i]
        stabilizer_images = []
        orbit = set()
        for rot, trans in symops:
            img = rot @ x + trans
            j = _match_index(cell, frac, symbols, img, symbols[i], tol)
            if j is None:
                raise D12Error("operation does not map atom {} onto the structure".format(i))
            orbit.add(j)
            if j == i:
                stabilizer_images.append(img - np.round(img - x))
        assigned[list(orbit)] = True
        x_sym = np.mean(stabilizer_images, axis=0)
        x_sym = x_sym - np.floor(x_sym + 1e-9)
        x_sym[np.abs(x_sym) < 1e-10] = 0.0
        sites.append((symbols[i], x_sym, len(orbit)))
    return sites


class GeometryDescription:
    """Everything needed for a CRYSTAL geometry block."""

    def __init__(self, sg_number, cellpar, sites, note=""):
        self.sg_number = int(sg_number)
        self.cellpar = [float(v) for v in cellpar]
        self.sites = sites  # list of (symbol, frac ndarray)
        self.note = note

    @property
    def parameters(self):
        return independent_cell_parameters(self.sg_number, self.cellpar)

    @property
    def unique_symbols(self):
        out = []
        for symbol, _ in self.sites:
            if symbol not in out:
                out.append(symbol)
        return out


def _try_setting(sg_number, cellpar, cell, frac, symbols, tol):
    """Find unique sites if the given cell is in CRYSTAL's setting."""
    if not cell_has_family_metric(sg_number, cellpar):
        return None
    symops = crystal_spacegroup(sg_number).get_symop()
    if operations_map_structure(cell, frac, symbols, symops, tol):
        shifted = frac
    else:
        shifted = None
        for shift in _origin_shift_candidates():
            trial = frac - shift
            if operations_map_structure(cell, trial, symbols, symops, tol):
                shifted = trial
                break
        if shifted is None:
            return None
    sites = symmetry_unique_sites(cell, shifted, symbols, symops, tol)
    return [(s, x) for s, x, _ in sites]


def _standardize_with_spglib(atoms, sg_number, tol):
    try:
        import spglib
    except ImportError:
        return None
    hall = None
    want_choice = "2" if sg_number in TWO_ORIGIN_CHOICE_GROUPS else None
    for h in range(1, 531):
        t = spglib.get_spacegroup_type(h)
        if t.number != sg_number:
            continue
        if want_choice is None or t.choice == want_choice:
            hall = h
            break
    if hall is None:
        return None
    cell_tuple = (atoms.cell.array, atoms.get_scaled_positions(), atoms.numbers)
    ds = spglib.get_symmetry_dataset(cell_tuple, symprec=tol, hall_number=hall)
    if ds is None or ds.number != sg_number:
        return None
    from ase import Atoms
    std = Atoms(numbers=ds.std_types, scaled_positions=ds.std_positions,
                cell=ds.std_lattice, pbc=True)
    return std


def describe_structure(atoms, sg_number=None, tol=DEFAULT_SITE_TOLERANCE, input_file=""):
    """Return a GeometryDescription of ``atoms`` in CRYSTAL's setting.

    ``sg_number`` defaults to the space group recorded in the CIF.
    """
    label = " from {}".format(input_file) if input_file else ""
    if sg_number is None:
        sg = atoms.info.get("spacegroup")
        sg_number = getattr(sg, "no", None)
    if sg_number is None:
        try:
            import spglib
            sg_number = spglib.get_symmetry_dataset(
                (atoms.cell.array, atoms.get_scaled_positions(), atoms.numbers),
                symprec=tol).number
            print("Note: no space group recorded{}; spglib detected {}.".format(label, sg_number))
        except Exception:
            print("Warning: could not identify the space group{}; 'P 1' will be used.".format(label))
            sg_number = 1
    sg_number = int(sg_number)

    cell = atoms.cell.array
    frac = atoms.get_scaled_positions(wrap=True)
    symbols = atoms.get_chemical_symbols()
    cellpar = atoms.cell.cellpar()

    sites = _try_setting(sg_number, cellpar, cell, frac, symbols, tol)
    if sites is not None:
        return GeometryDescription(sg_number, cellpar, sites)

    std = _standardize_with_spglib(atoms, sg_number, tol)
    if std is not None:
        s_cell = std.cell.array
        s_frac = std.get_scaled_positions(wrap=True)
        sites = _try_setting(sg_number, std.cell.cellpar(), s_cell, s_frac,
                             std.get_chemical_symbols(), tol)
        if sites is not None:
            note = ("Note: the cell{} is not in CRYSTAL's standard setting for space group {}; "
                    "it was transformed to that setting with spglib.".format(label, sg_number))
            print(note)
            return GeometryDescription(sg_number, std.cell.cellpar(), sites, note)

    note = ("Warning: could not express the structure{} in CRYSTAL's setting of space group {}; "
            "writing it in P 1 with all {} atoms of the CIF's own cell.".format(
                label, sg_number, len(atoms)))
    print(note)
    p1_sites = [(s, x) for s, x in zip(symbols, frac)]
    return GeometryDescription(1, cellpar, p1_sites, note)


# --------------------------------------------------------------------------- #
# Deck sections
# --------------------------------------------------------------------------- #
def format_geometry_block(geometry, conventional_numbers):
    """Text replacing GEOMETRY_INPUT_BLOCK (space group, cell, atoms)."""
    lines = [str(geometry.sg_number)]
    lines.append(" ".join("{:.8f}".format(p) for p in geometry.parameters))
    lines.append(str(len(geometry.sites)))
    for symbol, x in geometry.sites:
        lines.append("{:<3d} {:16.12f} {:16.12f} {:16.12f}  {}".format(
            conventional_numbers[symbol], x[0], x[1], x[2], symbol))
    return "\n".join(lines)


def extract_BULK_reference_geometry_with_sym(structure, input_file="", basis_set_directory=None):
    """Backward-compatible wrapper returning the geometry text."""
    geometry = describe_structure(structure, input_file=input_file)
    if basis_set_directory is not None:
        _, numbers = compile_basis_set(geometry.unique_symbols, basis_set_directory, input_file)
    else:
        from ase.data import atomic_numbers
        numbers = {s: atomic_numbers[s] for s in geometry.unique_symbols}
    return format_geometry_block(geometry, numbers)


def find_basis_set_file(atomic_number, basis_set_directory):
    matches = []
    for name in sorted(os.listdir(basis_set_directory)):
        path = os.path.join(basis_set_directory, name)
        if not os.path.isfile(path):
            continue
        numbers = re.findall(r"\d+", name)
        if len(numbers) == 1 and int(numbers[0]) == atomic_number:
            matches.append(path)
    if not matches:
        raise D12Error("no basis set for Z={} in '{}'".format(atomic_number, basis_set_directory))
    if len(matches) > 1:
        raise D12Error("several basis-set files for Z={} in '{}': {}".format(
            atomic_number, basis_set_directory, matches))
    return matches[0]


def compile_basis_set(symbols, basis_set_directory, input_file=""):
    """One basis block per unique element, terminated by '99 0' and END.

    ``symbols`` may be a list of element symbols or an ASE Atoms object.
    Returns (text, {symbol: conventional atomic number}).
    """
    from ase.data import atomic_numbers
    if hasattr(symbols, "get_chemical_symbols"):
        symbols = symbols.get_chemical_symbols()
    unique = []
    for s in symbols:
        if s not in unique:
            unique.append(s)
    blocks, conventional = [], {}
    for symbol in unique:
        path = find_basis_set_file(atomic_numbers[symbol], basis_set_directory)
        with open(path) as fh:
            text = fh.read()
        first = text.split()
        if not first:
            raise D12Error("basis-set file '{}' is empty".format(path))
        nat = int(first[0])
        if nat % 100 != atomic_numbers[symbol]:
            raise D12Error("basis-set file '{}' starts with {} which is not element {}".format(
                path, nat, symbol))
        conventional[symbol] = nat
        blocks.append(text.rstrip("\n") + "\n")
    return "".join(blocks) + "99 0\nEND", conventional


def determine_k_point_grid(cellpar_or_structure, k_point_criterion):
    """SHRINK block from the lengths of the cell written in the deck."""
    if hasattr(cellpar_or_structure, "cell"):
        a, b, c = cellpar_or_structure.cell.cellpar()[:3]
    else:
        a, b, c = list(cellpar_or_structure)[:3]
    ka = math.ceil(k_point_criterion / a)
    kb = math.ceil(k_point_criterion / b)
    kc = math.ceil(k_point_criterion / c)
    k_ISP = 2 * max(ka, kb, kc)
    return "SHRINK\n{:2d} {:2d}\n{:2d} {:2d} {:2d}".format(0, k_ISP, ka, kb, kc)


def instantiate_D12(input_geometry_file, output_D12, template_D12, calculation_name,
                    basis_set_directory, D12_type="BULK", k_point_criterion=40,
                    tol=DEFAULT_SITE_TOLERANCE):
    if D12_type != "BULK":
        raise D12Error("only BULK decks are supported (got '{}'); helpscripts/code/"
                       "create_d12_from_cif.py in the mendozacortesgroup GitHub can make SLABs"
                       .format(D12_type))
    structure = read(input_geometry_file)
    geometry = describe_structure(structure, tol=tol, input_file=input_geometry_file)
    basis_text, numbers = compile_basis_set(geometry.unique_symbols, basis_set_directory,
                                            input_geometry_file)
    replacements = {
        D12_template_keywords["Title"]: calculation_name,
        D12_template_keywords["Reference Geometry"]: format_geometry_block(geometry, numbers),
        D12_template_keywords["Basis Set"]: basis_text,
        D12_template_keywords["k-Points"]: determine_k_point_grid(geometry.cellpar,
                                                                  k_point_criterion),
    }
    with open(template_D12) as fh:
        text = fh.read()
    for key in ("Reference Geometry", "Basis Set", "k-Points"):
        if D12_template_keywords[key] not in text:
            raise D12Error("template '{}' has no {} placeholder".format(
                template_D12, D12_template_keywords[key]))
    for key, value in replacements.items():
        text = text.replace(key, value)
    with open(output_D12, "w") as fh:
        fh.write(text)
    return geometry


# --------------------------------------------------------------------------- #
# Reading a geometry block back (used by the tests, handy for checking decks)
# --------------------------------------------------------------------------- #
def parse_geometry_block(lines):
    """Parse 'sg / params / n / n atom lines' into (sg, params, [(Z, frac)])."""
    lines = [l for l in lines if l.strip()]
    sg = int(lines[0].split()[0])
    params = [float(x) for x in lines[1].split()]
    n = int(lines[2].split()[0])
    atoms = []
    for l in lines[3:3 + n]:
        tok = l.split()
        atoms.append((int(tok[0]) % 100, [float(t) for t in tok[1:4]]))
    return sg, params, atoms


def read_d12_geometry(path):
    """Geometry block of a CRYSTAL deck that uses the 'CRYSTAL / 0 0 0' form."""
    with open(path) as fh:
        lines = fh.read().splitlines()
    i = next(k for k, l in enumerate(lines) if l.strip() == "CRYSTAL")
    if lines[i + 1].split()[:3] != ["0", "0", "0"]:
        raise D12Error("only the '0 0 0' space-group convention is supported")
    return parse_geometry_block(lines[i + 2:])


def geometry_to_atoms(sg, params, atoms):
    """Expand a geometry block exactly as CRYSTAL does with '0 0 0'."""
    from ase.data import chemical_symbols
    symbols = [chemical_symbols[z] for z, _ in atoms]
    basis = [x for _, x in atoms]
    return crystal(symbols, basis, spacegroup=sg, setting=ase_setting(sg),
                   cellpar=full_cell_parameters(sg, params), symprec=1e-3,
                   onduplicates="error")


# --------------------------------------------------------------------------- #
# Command line
# --------------------------------------------------------------------------- #
def build_parser():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("-f", "--filename", required=True, help="Reference geometry (CIF)")
    parser.add_argument("-of", "--output_filename",
                        help="Output filename. Default: input with extension changed to .d12")
    parser.add_argument("-tf", "--template_filename", required=True,
                        help="Template deck with CALCULATION_NAME, GEOMETRY_INPUT_BLOCK, "
                             "BASIS_SET_BLOCK and K_POINTS_BLOCK placeholders.")
    parser.add_argument("-k", "--k_point", default=40, type=float,
                        help="k-point criterion: shrinking factor times lattice constant "
                             "along each direction is at least this value.")
    parser.add_argument("-bs", "--basis_sets", required=True, help="Directory containing basis sets.")
    parser.add_argument("-t", "--title", help="Calculation name. Default derived from the input file.")
    parser.add_argument("--site-tolerance", type=float, default=DEFAULT_SITE_TOLERANCE,
                        help="Distance (Angstrom) for identifying symmetry-equivalent atoms.")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    if not os.path.isfile(args.filename):
        print("Reference geometry file '{}' does not exist. Cannot create d12.".format(args.filename),
              file=sys.stderr)
        return 1
    output_filename = args.output_filename or os.path.splitext(args.filename)[0] + ".d12"
    if not os.path.isfile(args.template_filename):
        print("Template d12 file '{}' does not exist. Cannot create d12.".format(
            args.template_filename), file=sys.stderr)
        return 2
    if not os.path.isdir(args.basis_sets):
        print("Basis file directory '{}' does not exist. Cannot create d12.".format(args.basis_sets),
              file=sys.stderr)
        return 3
    title = args.title or "D12 created from '{}' using instantiate_D12.py".format(
        os.path.basename(args.filename))
    try:
        instantiate_D12(args.filename, output_filename, args.template_filename, title,
                        args.basis_sets, k_point_criterion=args.k_point,
                        tol=args.site_tolerance)
    except (D12Error, OSError, ValueError, KeyError) as exc:
        print("Cannot convert {} to d12: {}".format(args.filename, exc), file=sys.stderr)
        return 4
    print("Wrote {}".format(output_filename))
    return 0


if __name__ == "__main__":
    sys.exit(main())
