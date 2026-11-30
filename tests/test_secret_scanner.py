"""Tests for the repository secret/path scanner.

The provider-prefix tests below were added after running the scanner on a
file full of deliberately-shaped keys and finding it reported only the
OpenRouter one. Two gaps, both invisible in review because the scanner
prints a confident "No secrets or private paths detected":

- no pattern for ``nvapi-`` or ``hf_`` — the NVIDIA and HuggingFace prefixes
  that proxy/keypool.py::_KEY_PREFIXES actually loads — so detection of those
  two providers rested entirely on the high-entropy heuristic, which needs 16
  distinct characters;
- OpenAI's ``sk-proj-``/``sk-openai-``/``sk-svcacct-`` shapes carry a hyphen
  and so were invisible to the class-only ``sk-[a-zA-Z0-9]{48,}`` pattern.

The last test asserts coverage against the proxy's own prefix registry, so a
provider added there without a scanner pattern fails loudly instead of
drifting apart the way the original two did.
"""
from __future__ import annotations

import importlib.util
import tempfile
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

SCANNER_PATH = Path(__file__).resolve().parents[1] / ".github" / "scripts" / "scan_secrets.py"
_spec = importlib.util.spec_from_file_location("scan_secrets", SCANNER_PATH)
assert _spec is not None and _spec.loader is not None
scanner = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(scanner)

# A representative body per recognised prefix. Keys are fake and blocky on
# purpose: that is the shape that defeats the high-entropy heuristic, so these
# samples are the ones the explicit patterns have to catch.
PROVIDER_SAMPLES = [
    ("OpenRouter API key", "sk-or-v1-" + "ab12" * 8),
    ("Anthropic API key", "sk-ant-api03-" + "ab12" * 6),
    ("OpenAI API key", "sk-proj-" + "ab12" * 5),
    ("OpenAI API key", "sk-openai-" + "ab12" * 5),
    ("OpenAI API key", "sk-svcacct-" + "ab12" * 5),
    ("NVIDIA API key", "nvapi-" + "ab12" * 7),
    ("HuggingFace API key", "hf_" + "ab12" * 8),
    ("Google/Gemini API key", "AIza" + "ab12" * 9),
    ("Groq API key", "gsk_" + "ab12" * 8),
    ("xAI API key", "xai-" + "ab12" * 8),
    ("Perplexity API key", "pplx-" + "ab12" * 8),
    ("Google OAuth access token", "ya29." + "ab12" * 8),
    ("GitHub token", "ghp_" + "ab12" * 7),
    ("GitHub fine-grained token", "github_pat_" + "ab12" * 6),
    ("GitLab token", "glpat-" + "ab12" * 7),
    ("Slack token", "xoxb-" + "ab12" * 6),
]


def _names(findings):
    return {name for name, _, _ in findings}


def _scan_text(tmp_path, text):
    sample = tmp_path / "sample.py"   # .py: the allowlist skips *.md/*.txt
    sample.write_text(text, encoding="utf-8")
    return scanner.scan_file(str(sample))


class TestTheHolesThatWereOpen:
    """Each of these passed clean before this round. The scanner printed a
    confident 'No secrets or private paths detected' over every one of them.

    They are grouped here because the lesson is the same each time: an
    allowlist written for prose (so docs can *describe* a key) was also
    swallowing real ones, and the only way that shows up is to feed the
    scanner a key in the shape that shipped.
    """

    KEYFILE_NAMES = ("keys.txt", "hf_keys.txt", "nvda_keys.txt", "id_rsa")
    DOC_EXTENSIONS = ("probe.md", "probe.env.example", "probe.sample",
                      "probe.template")

    def test_a_key_file_is_never_allowlisted_by_extension(self, tmp_path):
        """*.txt is allowlisted for docs, and the key files are called
        exactly that — so a force-added key file walked straight through."""
        for name in self.KEYFILE_NAMES:
            sample = tmp_path / name
            sample.write_text("sk-or-v1-" + "ab12" * 9 + "\n",
                              encoding="utf-8")
            findings = scanner.scan_file(str(sample))
            assert any(n == "OpenRouter API key" for n, _, _ in findings), (
                f"{name}: a key file passed because of its extension"
            )

    def test_a_key_file_also_gets_the_generic_patterns(self, tmp_path):
        """The extension allowlist must not silences the AMBIGUOUS patterns
        either. A key file is the one place a `password = ...` line is most
        certainly real, and it is exactly the file the allowlist would skip.

        This is the assertion that stops `and not key_file` being removed
        from doc_file: without it, key files keep the strong patterns and
        silently lose the generic ones, which reads as "still protected" but
        stops matching half the shapes.
        """
        sample = tmp_path / "keys.txt"
        sample.write_text("password = hunter2hunter2hunter\n", encoding="utf-8")
        findings = scanner.scan_file(str(sample))
        assert any(n == "Password" for n, _, _ in findings), (
            "a key file lost the generic patterns to the allowlist"
        )

    def test_a_key_in_a_documented_extension_is_still_flagged(self, tmp_path):
        """The extension allowlist describes keys in prose; it must not stop
        recognising one that IS a key."""
        for name in self.DOC_EXTENSIONS:
            sample = tmp_path / name
            sample.write_text("Bearer sk-ant-api03-" + "ab12" * 8 + "\n",
                              encoding="utf-8")
            findings = scanner.scan_file(str(sample))
            assert any(n == "Anthropic API key" for n, _, _ in findings), (
                f"{name}: strong patterns must not be softened by the allowlist"
            )

    # Assembled from fragments, exactly the way scan_secrets.py builds its
    # own path patterns: writing the header literally would make this test file
    # a permanent false positive for every --full run, and the fix for that is
    # always to suppress something, which is how the next real leak gets through.
    _PEM_HEADER = ("-----BEGIN " + "PRIVATE " + "KEY-----")

    # 40+ ASCII bytes carrying at least 16 distinct characters and a digit — the
    # exact combination the entropy heuristic exists for, embedded on a line
    # that a binary file produces. Line-scanning the file reports a "possible
    # secret" out of the raw byte run.
    _ENTROPY_RUN = (b"Ab1Cd2Ef3Gh4Ij5Kl6Mn7Op8Qr9St0Uv1Wx2Yz3" * 3)

    def test_binary_files_produce_no_garbage_findings(self, tmp_path):
        """Line-scanning a binary is where the entropy heuristic explodes.

        A byte run with 40+ characters and 16 distinct ones reads as a "possible
        secret" once decoded, so a naive scanner reports it — out of a raw byte
        run. One spurious finding per binary trains whoever reads the report to
        skim, which is its own kind of coverage failure.

        The assertion is deliberately a NEGATIVE one. A test that only checks a
        private key inside a binary passes either way (the text scanner finds
        that too), so it never proves the binary branch is reached — which is
        precisely why this guard went missing first.
        """
        sample = tmp_path / "blob.bin"
        sample.write_bytes(b"\x00\x01" + self._ENTROPY_RUN + b"\x00")
        assert scanner._looks_binary(str(sample)), (
            "this fixture stopped being binary — the test would no longer "
            "prove anything about the binary branch"
        )
        assert scanner.scan_file(str(sample)) == []

    def test_binary_files_are_still_checked_for_private_keys(self, tmp_path):
        """With the garbage gone, the one exception worth keeping: a key
        header inside a binary still has to be reported."""
        sample = tmp_path / "image.png"
        sample.write_bytes(b"\x89PNG\x00\x00\x00" + self._PEM_HEADER.encode())
        assert any(n == "Private key" for n, _, _ in
                   scanner.scan_file(str(sample)))

    def test_per_line_allow_comment_is_honoured(self, tmp_path):
        sample = tmp_path / "sample.py"
        sample.write_text(
            "kept = 'sk-or-v1-" + "ab12" * 9 + "'  # gitleaks:allow\n",
            encoding="utf-8",
        )
        assert scanner.scan_file(str(sample)) == []

    def test_allow_comment_does_not_suppress_the_next_line(self, tmp_path):
        """The comment is per line, not per file: suppressing a reviewed line
        must not blind the scanner to everything after it."""
        sample = tmp_path / "sample.py"
        sample.write_text(
            "ok = 1  # gitleaks:allow\n"
            "bad = 'sk-or-v1-" + "ab12" * 9 + "'\n",
            encoding="utf-8",
        )
        findings = scanner.scan_file(str(sample))
        assert any(n == "OpenRouter API key" for n, _, _ in findings)

    def test_lockfile_entropy_noise_is_not_a_finding(self, tmp_path):
        sample = tmp_path / "package-lock.json"
        sample.write_text(
            '"integrity": "sha512-bX9F2pQ7vN4zR8wA1cD6hJ3mT5yB0gL2sE9'
            'iU4oP7aC1dF6vB0gL2sE9iU4oP"\n',
            encoding="utf-8",
        )
        names = _names(scanner.scan_file(str(sample)))
        assert "High-entropy string (possible secret)" not in names


class TestFullMode:
    """pre-commit and pre-push scan the DIFF, so a key already sitting in a
    tracked file never fails anything. --full is the mode that closes it."""

    def test_get_tracked_files_returns_the_tree(self):
        files = scanner.get_tracked_files()
        assert any(f.endswith("pyproject.toml") or f.endswith("README.md")
                   for f in files) or len(files) > 10, files[:5]

    def test_full_mode_is_selectable(self):
        assert getattr(scanner, "MODES", None), "MODES table disappeared"
        assert "--full" in scanner.MODES

    def test_no_real_secret_in_the_tracked_tree(self):
        """Run the full scan, not just the diff."""
        files = scanner.get_tracked_files()
        findings = []
        for f in files:
            if not (Path(scanner.__file__).parent.parent / f).is_file():
                continue
            findings.extend(scanner.scan_file(
                str(Path(scanner.__file__).parent.parent / f)))
        assert findings == [], findings[:8]


def test_scanner_does_not_flag_its_own_pattern_definitions():
    assert scanner.scan_file(str(SCANNER_PATH)) == []


def test_path_exempt_matches_absolute_and_relative_paths():
    """The exemption must not depend on how the caller spells the path.

    git ls-files yields relative paths, so an equality check works there — and
    that is exactly why the first version looked correct. A caller passing an
    absolute path bypassed it, and the scanner failed its own file.
    """
    rel = '.github/scripts/scan_secrets.py'
    assert scanner.is_path_exempt(rel)
    assert scanner.is_path_exempt('/home/x/Projects/Sharing_atlas/' + rel)
    assert scanner.is_path_exempt('somewhere/else/' + rel)
    # A different file with a similar name must NOT be exempt.
    assert not scanner.is_path_exempt('.github/scripts/other.py')
    assert not scanner.is_path_exempt('my_scan_secrets.py')


def test_absolute_path_scan_of_the_scanner_is_clean():
    """And the exemption actually takes effect for that caller."""
    assert scanner.scan_file(str(SCANNER_PATH)) == []


def test_separator_and_long_test_name_are_not_high_entropy(tmp_path):
    sample = tmp_path / "sample.py"
    sample.write_text(
        "# ------------------------------------------------------------\n"
        "def test_correct_password_forwards_the_clear_request(): pass\n",
        encoding="utf-8",
    )

    findings = scanner.scan_file(str(sample))

    assert not any(name == "High-entropy string (possible secret)" for name, _, _ in findings)
    assert not any(name == "Password" for name, _, _ in findings)


def test_high_entropy_token_is_reported(tmp_path):
    candidate = "Kx9F2pQ7vN4zR8wA1cD6hJ3mT5yB0gL2sE9iU4oP7aC1dF6"
    sample = tmp_path / "sample.py"
    sample.write_text(candidate, encoding="utf-8")

    findings = scanner.scan_file(str(sample))

    assert any(name == "High-entropy string (possible secret)" for name, _, _ in findings)


class TestProviderPrefixCoverage:
    """Each prefix must be caught on its own, without the entropy heuristic."""

    def test_every_sample_is_flagged(self, tmp_path):
        text = "\n".join(f"key = {sample}" for _, sample in PROVIDER_SAMPLES)
        names = _names(_scan_text(tmp_path, text))
        missing = [
            want for want, _ in PROVIDER_SAMPLES if want not in names
        ]
        assert not missing, f"prefixes the scanner did not flag: {missing}"

    def test_the_proxy_prefixes_are_all_covered(self):
        """The invariant: every prefix the proxy loads must be recognisable.

        Read from proxy/keypool.py::_KEY_PREFIXES rather than from a list in
        this file, so adding a provider there and forgetting the scanner
        pattern fails here instead of silently shipping.
        """
        import sys
        repo = Path(__file__).resolve().parents[1]
        if str(repo) not in sys.path:
            sys.path.insert(0, str(repo))

        from proxy.keypool import _KEY_PREFIXES

        text = "\n".join(f"key = {prefix}{'ab12' * 8}"
                         for prefix in _KEY_PREFIXES)
        with tempfile.TemporaryDirectory() as td:
            findings = _scan_text(Path(td), text)

        matched = set()
        for prefix in _KEY_PREFIXES:
            for _name, value, _line in findings:
                if value.startswith(prefix):
                    # A named pattern matched, not the entropy fallback.
                    if _name != "High-entropy string (possible secret)":
                        matched.add(prefix)
        assert set(_KEY_PREFIXES) == matched, (
            f"prefixes with no explicit scanner pattern: "
            f"{set(_KEY_PREFIXES) - matched}"
        )

    def test_samples_are_deliberately_blocky(self):
        """The samples must have too few distinct characters for the entropy
        rule — that is the exact shape nvapi-/hf_ keys took to slip through
        undetected. If a sample ever stops being blocky, it silently stops
        testing the gap."""
        for provider, sample in PROVIDER_SAMPLES:
            assert len(set(sample)) < 16, (
                f"{provider} sample is no longer blocky ({len(set(sample))} "
                "distinct chars) — it would now pass the entropy heuristic and "
                "stop testing what the explicit patterns are for"
            )

    def test_openai_prefixed_shapes_are_matched(self, tmp_path):
        text = (
            "a = sk-proj-" + "ab12" * 6 + "\n"
            "b = sk-openai-" + "ab12" * 6 + "\n"
            "c = sk-svcacct-" + "ab12" * 6 + "\n"
        )
        findings = _scan_text(tmp_path, text)
        assert all(name == "OpenAI API key" for name, _, _ in findings), findings
        assert len(findings) >= 3

    def test_github_tokens_are_matched(self, tmp_path):
        text = (
            "ghp_" + "ab12" * 8 + "\n"
            "github_pat_" + "ab12" * 6 + "\n"
            "glpat-" + "ab12" * 6 + "\n"
            "xoxb-" + "ab12" * 6 + "\n"
        )
        names = _names(_scan_text(tmp_path, text))
        assert "GitHub token" in names
        assert "GitHub fine-grained token" in names
        assert "GitLab token" in names
        assert "Slack token" in names


class TestNoFalsePositives:
    """Widening the patterns must not break the clean tree."""

    def test_own_pattern_definitions_are_skipped(self):
        assert scanner.scan_file(str(SCANNER_PATH)) == []

    def test_ordinary_code_is_not_flagged(self, tmp_path):
        text = (
            "from pathlib import Path\n"
            "import subprocess\n"
            "\n"
            "LONG_NAME = 'abcdefghijklmnopqrstuvwxyz0123456789'\n"
            "print('hello world', 42, 0.5)\n"
        )
        findings = _scan_text(tmp_path, text)
        assert findings == [], findings

    # Findings that are not secrets and are expected in a tracked tree.
    NOISE = {
        "High-entropy string (possible secret)",   # package-lock.json hashes
    }

    def test_no_real_secret_anywhere_in_the_tracked_tree(self):
        """The scanner only guards the DIFF, so a key in an existing tracked
        file would never fail a push. This closes that hole: it scans every
        tracked file and fails on any real key-shaped finding.

        The entropy heuristic is excluded on purpose — it is noisy by design
        (86 hits in package-lock.json alone) and its job is to be a hint, not
        a gate. A NAMED pattern firing outside the files that legitimately
        contain such names is the signal worth failing on.
        """
        import subprocess
        repo = Path(__file__).resolve().parents[1]
        listed = subprocess.run(
            ["git", "ls-files"], cwd=repo, capture_output=True, text=True,
        )
        findings = []
        for f in listed.stdout.splitlines():
            p = repo / f
            if not p.is_file():
                continue
            for name, value, line in scanner.scan_file(str(p)):
                if name in self.NOISE:
                    continue
                # The scanner's own regex definitions and .gitleaks.toml name
                # the prefixes on purpose; they are matched text, not secrets.
                # A test that exercises Windows path handling must contain a
                # Windows path, and the scanner tests must contain key-shaped
                # strings — both are fixtures, not leaks.
                if f.endswith(("scan_secrets.py", ".gitleaks.toml",
                               "test_windows_shim.py", "test_secret_scanner.py")):
                    continue
                findings.append((f, line, name, value[:60]))
        assert findings == [], findings[:8]


def test_pre_push_scans_the_remote_ref_from_hook_input():
    local_sha = "a" * 40
    remote_sha = "b" * 40
    hook_input = f"refs/heads/local {local_sha} refs/heads/feature {remote_sha}\n"
    result = CompletedProcess(args=[], returncode=0, stdout="proxy/main.py\n", stderr="")

    with patch.object(scanner.sys, "stdin") as stdin, patch.object(scanner.subprocess, "run", return_value=result) as run:
        stdin.isatty.return_value = False
        stdin.read.return_value = hook_input
        files = scanner.get_pushed_files()

    assert files == ["proxy/main.py"]
    run.assert_called_once_with(
        ["git", "diff", "--name-only", f"{remote_sha}...{local_sha}"],
        capture_output=True,
        text=True,
        check=True,
    )
