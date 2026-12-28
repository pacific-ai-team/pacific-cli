"""Compare dependency inventories without installing or importing project code."""

import concurrent.futures
import functools
import json
import re
import subprocess
import sys
import tomllib
import urllib.parse
import urllib.request
from pathlib import PurePosixPath

ALLOWED = frozenset(
    """
MIT Apache-2.0 Apache-1.1 BSD-2-Clause BSD-3-Clause BSD-3-Clause-Clear
ISC 0BSD BlueOak-1.0.0 BSL-1.0 CC0-1.0 MIT-0 Unlicense Zlib
Python-2.0 PSF-2.0 HPND PostgreSQL Unicode-3.0 Unicode-DFS-2016
WTFPL X11 BSD-2-Clause-Patent NCSA
""".lower().split()
)
ALIASES = {
    "mit license": "MIT",
    "the mit license": "MIT",
    "apache license 2.0": "Apache-2.0",
    "apache 2.0": "Apache-2.0",
    "apache software license": "Apache-2.0",
    "bsd 3-clause license": "BSD-3-Clause",
    "bsd 2-clause license": "BSD-2-Clause",
}


def permitted(value):
    if not isinstance(value, str) or not value.strip():
        return False
    value = value.strip().lower()
    tokens = iter(re.findall(r"[()]|[^()\s]+", ALIASES.get(value, value).lower()))
    token = next(tokens, None)

    def atom():
        nonlocal token
        item = token
        token = next(tokens, None)
        if item == "(":
            result = expression()
            if token != ")":
                raise ValueError
            token = next(tokens, None)
            return result
        if not item or item in ("and", "or", ")", "with"):
            raise ValueError
        if token == "with":
            if next(tokens, None) in (None, "(", ")", "or", "and", "with"):
                raise ValueError
            token = next(tokens, None)
            return False
        return item in ALLOWED

    def conjunction():
        nonlocal token
        result = atom()
        while token == "and":
            token = next(tokens, None)
            result &= atom()
        return result

    def expression():
        nonlocal token
        result = conjunction()
        while token == "or":
            token = next(tokens, None)
            result |= conjunction()
        return result

    try:
        return expression() and token is None
    except (ValueError, RecursionError):
        return False


def git(*args):
    return subprocess.check_output(["git", *args]).decode()


def go_inventory(name, content):
    entries = set()
    block = None
    for raw in content.splitlines():
        words = raw.partition("//")[0].split()
        if not words:
            continue
        if name == "go.sum":
            module, version, checksum = words
            entries.add(
                ("go", module, version.removesuffix("/go.mod"), version, checksum, "")
            )
            continue
        if words == [")"]:
            block = None
            continue
        if words[-1] == "(":
            block = words[0]
            continue
        directive = block or words.pop(0)
        if directive == "require":
            module, version = words
            entries.add(("go", module.strip('"'), version, "", "", ""))
        elif directive in ("replace", "use", "tool"):
            entries.add(("unknown", words[0], "", raw.strip(), "", ""))
    return entries


def pnpm_inventory(content):
    if not re.search(r"""^lockfileVersion:\s*['"]?9\.0['"]?\s*$""", content, re.M):
        raise ValueError("Expected a pnpm v9 lockfile")
    packages = re.search(r"^packages:\s*$(.*?)(?=^\S|\Z)", content, re.M | re.S)
    if not packages:
        raise ValueError("Missing pnpm packages")
    entries = set()
    for item in re.split(r"(?=^  \S)", packages[1], flags=re.M):
        if not item.strip():
            continue
        key, _, source = item.strip().partition("\n")
        package, sep, version = key.removesuffix(":").strip("'\\\"").rpartition("@")
        if (
            not sep
            or not package
            or not re.fullmatch(r"[\d][\w.+-]*", version)
            or "tarball:" in source
        ):
            raise ValueError(f"Unsupported pnpm source: {key}")
        entries.add(("npm", package, version, source, "", ""))
    return entries


def inventory(path, content):
    """Identity includes source and integrity so repointed packages are rechecked."""
    entries = set()
    name = path.name
    if name in ("go.mod", "go.sum", "go.work"):
        return go_inventory(name, content)
    if name == "pnpm-lock.yaml":
        return pnpm_inventory(content)

    def add(system, package, version, source="", integrity="", license_text=""):
        entries.add((system, package, version, source, str(integrity), license_text))

    if name in ("package-lock.json", "npm-shrinkwrap.json"):
        packages = json.loads(content)["packages"]
        for key, item in packages.items():
            if not key or "node_modules/" not in key:
                continue
            package = item.get("name") or key.rsplit("node_modules/", 1)[1]
            url = item.get("resolved", "")
            registry = url.startswith("https://registry.npmjs.org/") or (
                not url and item.get("inBundle")
            )
            add(
                "npm" if registry else "unknown",
                package,
                item.get("version", ""),
                url,
                item.get("integrity"),
                str(item.get("license", "")),
            )
    elif name in ("uv.lock", "poetry.lock", "Cargo.lock"):
        for item in tomllib.loads(content)["package"]:
            source = item.get("source")
            system = "unknown"
            if name == "Cargo.lock":
                if not source:
                    continue
                if source == "registry+https://github.com/rust-lang/crates.io-index":
                    system = "cargo"
            elif name == "poetry.lock" and not source:
                system = "pypi"
            elif isinstance(source, dict):
                if source.get("editable") == "." or source.get("virtual") == ".":
                    continue
                if source.get("registry", "").rstrip("/") == "https://pypi.org/simple":
                    system = "pypi"
            hashes = [
                item.get("checksum"),
                item.get("sdist"),
                item.get("wheels"),
                item.get("files"),
            ]
            add(
                system,
                item["name"],
                item.get("version", ""),
                json.dumps(source, sort_keys=True),
                hashes,
            )
    elif name.startswith(("requirements", "constraints")) and name.endswith(
        (".txt", ".in")
    ):
        for line in content.replace("\\\n", " ").splitlines():
            spec = line.partition("#")[0].strip()
            if not spec:
                continue
            match = re.fullmatch(
                r"([\w.-]+)(?:\[[^]]+\])?\s*==\s*([\w.+!-]+)",
                spec.partition(";")[0].strip(),
            )
            if match:
                add("pypi", *match.groups(), spec)
            else:
                add("unknown", "unlocked requirement", "", spec)
    return entries


def manifest(path, content):
    if path.name == "package.json":
        data = json.loads(content)
        return {
            key: data[key]
            for key in (
                "dependencies",
                "optionalDependencies",
                "devDependencies",
                "peerDependencies",
                "overrides",
                "workspaces",
            )
            if key in data
        }
    data = tomllib.loads(content)
    if path.name == "Cargo.toml":
        return {
            k: v
            for k, v in data.items()
            if k.endswith("dependencies")
            or k in ("target", "workspace", "patch", "replace")
        }
    project = data.get("project", {})
    tools = data.get("tool", {})
    poetry = tools.get("poetry", {})
    return [
        data.get("build-system", {}).get("requires"),
        project.get("dependencies"),
        project.get("optional-dependencies"),
        data.get("dependency-groups"),
        tools.get("uv"),
        poetry.get("dependencies"),
        poetry.get("group"),
        poetry.get("dev-dependencies"),
        poetry.get("source"),
    ]


LOCKS = {
    "package.json": ("package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml"),
    "pyproject.toml": ("uv.lock", "poetry.lock"),
    "Cargo.toml": ("Cargo.lock",),
}
UNSUPPORTED = {
    "yarn.lock",
    "setup.py",
    "Package.resolved",
    "Package.swift",
    "bun.lock",
    "bun.lockb",
    "Pipfile.lock",
    "pdm.lock",
}


# Guard new ad hoc installs in build recipes. The same command can move within
# a file without creating a dependency. Keep the complete logical command so a
# package added on a continuation line also appears in the comparison.
INSTALL = re.compile(
    r"\b(?:(?:pip[\d.]*|pipx|cargo|npm|pnpm|yarn|brew|apt(?:-get)?|dnf|yum|gem)\s+"
    r"(?:[-\w=]+\s+)*(?:install|i|add|ci)\b|apk\s+add\b|uv\s+(?:add|tool\s+install)\b|npx\s+|uvx\s+)"
)


def install_commands(content):
    result = set()
    for line in content.replace("\\\n", " ").splitlines():
        if line.lstrip().startswith("#"):
            continue
        for part in re.split(r"[;&|]", line):
            match = INSTALL.search(part)
            if match:
                command = " ".join(part[match.start() :].split())
                if not re.fullmatch(
                    r"npm ci(?: --(?:no-audit|no-fund|ignore-scripts))*", command
                ):
                    result.add(command)
    return result


def recipe(path):
    return (
        path.name.startswith(("Dockerfile", "Makefile", "Containerfile"))
        or path.suffix in (".sh", ".bash", ".Dockerfile")
        or path.parts[:2] == (".github", "workflows")
    )


def changes(base, head):
    def paths(ref):
        return set(git("ls-tree", "-rz", "--name-only", ref).split("\0"))

    before, after = paths(base), paths(head)
    changed = set(
        git("diff", "--no-renames", "--name-only", "-z", base, head).split("\0")
    )
    errors, additions = [], []
    for filename in sorted(changed - {""}):
        path = PurePosixPath(filename)
        if path.name in UNSUPPORTED and filename in after:
            errors.append(f"{path}: unsupported lockfile")
            continue
        is_lock = any(path.name in locks for locks in LOCKS.values())
        if is_lock and filename not in after:
            for project, locks in LOCKS.items():
                if path.name in locks and str(path.with_name(project)) in after:
                    errors.append(f"{path}: lock removed while {project} remains")
            continue
        if filename not in after or not (
            is_lock
            or path.name in ("go.mod", "go.sum", "go.work")
            or recipe(path)
            or path.name in LOCKS
            or path.name.startswith(("requirements", "constraints"))
            and path.suffix in (".txt", ".in")
        ):
            continue
        old = git("show", f"{base}:{path}") if filename in before else ""
        new = git("show", f"{head}:{path}")
        if recipe(path):
            if install_commands(new) - install_commands(old):
                errors.append(
                    f"{path}: new inline install; use a checked lockfile or request policy review"
                )
            continue
        if path.name in LOCKS:
            previous = (
                manifest(path, old or "{}")
                if path.suffix == ".json"
                else manifest(path, old)
            )
            current = manifest(path, new)
            if current != previous:
                locks = {str(path.with_name(lock)) for lock in LOCKS[path.name]}
                if path.name == "package.json":
                    locks.update(
                        str(parent / "pnpm-lock.yaml") for parent in path.parents
                    )
                if not locks & changed & after:
                    errors.append(
                        f"{path}: dependency declarations changed without a matching lock update"
                    )
            continue
        prior = inventory(path, old) if old else set()
        additions.extend((path, entry) for entry in inventory(path, new) - prior)
    return additions, errors


@functools.cache
def licenses(system, name, version):
    if system == "pypi":
        name = re.sub(r"[-_.]+", "-", name.lower())
    encoded = "/versions/".join(
        urllib.parse.quote(part, safe="") for part in (name, version)
    )
    url = f"https://api.deps.dev/v3/systems/{system}/packages/{encoded}"
    with urllib.request.urlopen(url, timeout=12) as response:
        return json.load(response)["licenses"]


def check(change):
    path, (system, name, version, _, _, declared) = change
    label = f"{path}: {name}@{version}"
    if system == "go" and not name.startswith(
        (
            "github.com/",
            "golang.org/",
            "google.golang.org/",
            "gopkg.in/",
            "go.opentelemetry.io/",
            "go.uber.org/",
            "k8s.io/",
            "sigs.k8s.io/",
        )
    ):
        return f"{label}: unverified Go module host"
    if name.lower().startswith(
        ("github.com/pacific-ai-team/", "github.com/pacific-ai/")
    ):
        return f"{label}: private module requires review"
    if (
        system == "unknown"
        or not version
        or name.lower().startswith(("@pacific/", "@pacific-ai/", "@pacific-ai-team/"))
    ):
        return f"{label}: unsupported source or missing exact version"
    if declared and not permitted(declared):
        return f"{label}: lockfile declares {declared}"
    try:
        found = licenses(system, name, version)
    except (OSError, ValueError, KeyError) as error:
        return f"{label}: license lookup failed ({error})"
    if (
        not isinstance(found, list)
        or not found
        or not all(permitted(value) for value in found)
    ):
        return f"{label}: license not allowed or unknown: {found!r}"
    return None


def run(base, head):
    additions, errors = changes(base, head)
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        errors.extend(filter(None, pool.map(check, additions)))
    for error in sorted(errors):
        print("Blocked:", repr(error))
    print(
        f"Checked {len(additions)} new/changed packages. {len(errors)} policy violations."
    )
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(run(*sys.argv[1:]))
