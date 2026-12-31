# fixtures/ holds sample repo doc trees used AS TEST DATA (copied into a tmp
# dir and mutated by test_validate_docs.py). They are markdown, not Python, so
# pytest would not collect them anyway, but ignore the dir explicitly to keep
# discovery from ever walking into it.
collect_ignore = ["fixtures"]

import os
import shutil
import sys
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
FIXTURES = TESTS_DIR / "fixtures"
SCRIPTS = TESTS_DIR.parent / "scripts"

# Import the validator as a module (standard-library-only, no install step).
sys.path.insert(0, str(SCRIPTS))

_D2_FAKE_SCRIPT = """import os
import sys

args = sys.argv[1:]

if "--version" in args:
    print("0.7.1")
    sys.exit(0)

if "validate" in args:
    idx = args.index("validate")
    target = args[idx + 1]
    with open(target, "r", encoding="utf-8", errors="replace") as f:
        content = f.read()
    if "__SYNTAX_ERROR__" in content or "syntax error" in content or "invalid d2" in content or "unclosed" in content:
        sys.stderr.write("syntax error\\n")
        sys.exit(1)
    sys.exit(0)

if "fmt" in args:
    content = sys.stdin.read()
    if "__UNFORMATTED__" in content:
        sys.stdout.write(content.replace("__UNFORMATTED__", ""))
    else:
        sys.stdout.write(content)
    sys.exit(0)

if len(args) >= 2:
    src_path = args[-2]
    out_svg = args[-1]
    if os.path.exists(src_path):
        with open(src_path, "r", encoding="utf-8", errors="replace") as f:
            content = f.read()
        if "__COMPILE_ERROR__" in content or "compile error" in content or "__SYNTAX_ERROR__" in content or "invalid d2" in content or "syntax error" in content or "broken" in content:
            sys.stderr.write("compile error\\n")
            sys.exit(1)
    svg_content = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><g class="d2-root"><rect width="100" height="100" fill="#fff"/></g></svg>'
    with open(out_svg, "w", encoding="utf-8") as f:
        f.write(svg_content)
    sys.exit(0)

sys.exit(0)
"""


@pytest.fixture(scope="session")
def _fake_d2_dir(tmp_path_factory: pytest.TempPathFactory) -> Path | None:
    if shutil.which("d2") is not None:
        return None
    bin_dir = tmp_path_factory.mktemp("fake_d2_bin")
    d2_script = bin_dir / "d2"
    d2_script.write_text(f"#!{sys.executable}\n" + _D2_FAKE_SCRIPT, encoding="utf-8")
    d2_script.chmod(0o755)
    return bin_dir


@pytest.fixture(autouse=True)
def _ensure_d2_on_path(_fake_d2_dir: Path | None, monkeypatch: pytest.MonkeyPatch) -> None:
    if _fake_d2_dir is not None:
        current_path = os.environ.get("PATH", "")
        monkeypatch.setenv("PATH", f"{_fake_d2_dir}:{current_path}" if current_path else str(_fake_d2_dir))



@pytest.fixture(scope="session")
def conformant_src() -> Path:
    return FIXTURES / "conformant"


@pytest.fixture
def make_repo(tmp_path):
    """Factory: copy the conformant fixture into a fresh tmp dir so a test can
    mutate exactly one thing and check that one rule fires."""

    def _make(name: str = "repo") -> Path:
        dest = tmp_path / name
        shutil.copytree(FIXTURES / "conformant", dest)
        return dest

    return _make
