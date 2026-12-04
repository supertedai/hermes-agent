"""Program-running read-tool flags under other names and abbreviated spellings.

Card t_ffe25a42. Measured 2026-12-04 on Ubuntu (uutils sort as /usr/bin/sort,
GNU coreutils 9.7 as gnusort) — every form flagged below EXECUTED a payload:
  gnusort --compress-program=prog        coreutils sort --compress-program=prog
  sort --compress=prog / --com=prog      gnusort --compress-prog prog
  man --pag=prog
while `rg --pr prog` is rejected by ripgrep ("unrecognized flag").
"""

import pytest

from tools.approval import detect_dangerous_command, detect_hardline_command


@pytest.mark.parametrize(
    "command",
    [
        # Other names for GNU sort.
        "gnusort --compress-program=sh names.txt",
        "gnusort --compress-program sh names.txt",
        "/usr/bin/gnusort --compress-program=sh names.txt",
        "gsort --compress-program=sh names.txt",
        "GNUSORT --compress-program=sh names.txt",
        # Multicall coreutils.
        "coreutils sort --compress-program=sh names.txt",
        "/usr/bin/coreutils sort --compress-program sh names.txt",
        "coreutils gnusort --compress-program=sh names.txt",
        # GNU single-binary coreutils names the utility in an option.
        "coreutils --coreutils-prog=sort --compress-program=sh names.txt",
        "coreutils --coreutils-prog=sort --com=sh names.txt",
        "coreutils --coreutils-prog-shebang=sort script.sh --compress-program=sh names.txt",
        # An owning option or `--` in the SCRIPT slot must not swallow the flag:
        # GNU makes SCRIPT the utility's argv[0], never an option.
        "coreutils --coreutils-prog-shebang=sort --output --compress-program=sh names.txt",
        "coreutils --coreutils-prog-shebang=sort -o --compress-program=sh names.txt",
        "coreutils --coreutils-prog-shebang=sort -- --compress-program=sh names.txt",
        "coreutils --coreutils-prog-shebang=man -P --pager=sh ls",
        # Abbreviated long options (getopt_long / argp prefixes).
        "sort --compress=sh names.txt",
        "sort --com=sh names.txt",
        "sort --compress-prog sh names.txt",
        "gnusort --compress=sh names.txt",
        "coreutils sort --com=sh names.txt",
        "man --pag=sh ls",
        "man --pag sh ls",
        "man --ht=sh ls",
        "ag --pag=sh needle",
        # Wrappers the detector already understands keep working with aliases.
        "env gnusort --compress-program=sh names.txt",
        "sudo coreutils sort --compress=sh names.txt",
    ],
)
def test_program_running_flag_is_flagged_under_alias_or_abbreviation(command):
    is_dangerous, _, description = detect_dangerous_command(command)
    assert is_dangerous, command
    assert "arbitrary program execution via" in description


@pytest.mark.parametrize(
    "command",
    [
        # ripgrep rejects abbreviated long flags; `--pr` runs nothing.
        "rg --pr=sh needle file.txt",
        "rg --pr sh needle file.txt",
        # Exact spellings of other argument-taking options still own the next token.
        "gnusort --output --compress-program names.txt",
        "gnusort -o --compress-program names.txt",
        "coreutils sort --output --compress-program names.txt",
        # Ordinary use of the same binaries.
        "gnusort -k1 names.txt",
        "gsort -n names.txt",
        "coreutils ls -l",
        "coreutils",
        "coreutils --coreutils-prog=sort -n names.txt",
        "coreutils --coreutils-prog=ls -l",
        "sort --check names.txt",
        "sort --buffer-size=1K names.txt",
        "man --path ls",
        # `--` ends options; a later look-alike is an operand.
        "gnusort -- --compress=sh",
        # A bare `--` names no option (GNU sort: "unrecognized option").
        "sort -- names.txt",
        "sort --=sh names.txt",
    ],
)
def test_ordinary_use_is_not_flagged(command):
    assert detect_dangerous_command(command) == (False, None, None), command
    assert detect_hardline_command(command) == (False, None), command


@pytest.mark.parametrize(
    "command",
    [
        "gnusort --compress-program='sh",
        "coreutils sort --compress-program='sh",
        # A multicall binary can be any utility, so a malformed tail fails closed.
        "coreutils ls 'x",
    ],
)
def test_malformed_alias_or_multicall_command_fails_closed(command):
    is_dangerous, _, description = detect_dangerous_command(command)
    assert is_dangerous, command
    assert "malformed" in description


def test_gnu_shebang_multicall_scans_script_operand_conservatively():
    # Both readings (with and without SCRIPT) are scanned, so a look-alike
    # script name over-flags rather than hiding anything.
    assert detect_dangerous_command(
        "coreutils --coreutils-prog-shebang=sort --compress-program=x.sh names.txt")[0]


def test_ambiguous_prefix_is_flagged_conservatively():
    # GNU sort rejects `--c` as ambiguous (--check / --compress-program) and
    # runs nothing. Reporting it costs one approval prompt; the alternative
    # is modelling every option the binary has.
    assert detect_dangerous_command("sort --c=sh names.txt")[0]


def test_ripgrep_is_not_treated_as_abbreviating():
    from tools.approval import _READ_TOOLS_ABBREVIATING_LONG_OPTIONS

    assert "rg" not in _READ_TOOLS_ABBREVIATING_LONG_OPTIONS
    assert {"sort", "man", "ag"} <= _READ_TOOLS_ABBREVIATING_LONG_OPTIONS


@pytest.mark.parametrize(
    "command",
    [
        "gnusort --compress-program='rm -rf /' names.txt",
        "coreutils sort --compress='rm -rf /' names.txt",
        "sort --com='rm -rf /' names.txt",
        "coreutils --coreutils-prog=sort --compress-program='rm -rf /' names.txt",
        "coreutils --coreutils-prog-shebang=sort -- --compress-program='rm -rf /' names.txt",
    ],
)
def test_alias_and_abbreviation_payloads_reach_hardline_floor(command):
    is_hardline, _ = detect_hardline_command(command)
    assert is_hardline, command
