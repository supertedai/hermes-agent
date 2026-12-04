"""Command-running wrappers must not hide the command they run (card t_72cd2c9f).

Before the wrapper grammar, the detector only understood sudo/env/exec/nohup/
setsid/time/command/builtin. Measured 2026-12-04 on mwp/uosh-automation-01:
`nice python3 -c x`, `timeout 5 python3 -c x`, `stdbuf -o0 bash -c x`,
`xargs sort --compress-program=sh` and `doas sort --compress-program=sh f`
were all allowed, and the hardline floor let `nice rm -rf /`,
`timeout 5 rm -rf /`, `xargs rm -rf /` and `doas rm -rf /` through.
Option grammars are taken from the binaries' --help (uutils + GNU coreutils,
util-linux, GNU findutils) and OpenBSD doas(1).
"""

import pytest

from tools.approval import detect_dangerous_command, detect_hardline_command


# ---- exec flags behind wrappers ---------------------------------------------

@pytest.mark.parametrize(
    "command",
    [
        "nice python3 -c x",
        "nice -n 5 python3 -c x",
        "nice -n5 python3 -c x",
        "nice --adjustment=5 python3 -c x",
        "nice --adjustment 5 python3 -c x",
        "nice -5 python3 -c x",
        "/usr/bin/nice python3 -c x",
        "ionice -c3 rg --pre=sh needle file.txt",
        "ionice -c 2 -n 7 python3 -c x",
        "ionice -t python3 -c x",
        "timeout 5 python3 -c x",
        "timeout -s KILL 5 python3 -c x",
        "timeout --signal=KILL -k 2 5 python3 -c x",
        "timeout --preserve-status 5s bash -c x",
        "timeout -- 5 python3 -c x",
        "stdbuf -o0 bash -c x",
        "stdbuf -oL -eL python3 -c x",
        "stdbuf --output=L python3 -c x",
        "stdbuf -i 0 python3 -c x",
        "chrt -r 10 python3 -c x",
        "chrt --idle 0 python3 -c x",
        "chrt -d -T 1000 -P 2000 -D 2000 0 python3 -c x",
        "taskset 0x3 python3 -c x",
        "taskset -c 0,1 python3 -c x",
        "doas python3 -c x",
        "doas -u root python3 -c x",
        "doas -n sort --compress-program=sh names.txt",
        "xargs sort --compress-program=sh",
        "xargs python3 -c x",
        "xargs -0 -n 1 python3 -c x",
        "xargs -I {} python3 -c x",
        "xargs -I{} python3 -c x",
        "xargs --max-args=1 python3 -c x",
        "xargs -P 4 -L 1 python3 -c x",
        "xargs -i python3 -c x",
        "xargs --replace python3 -c x",
        "flock /tmp/lock python3 -c x",
        "flock -w 5 /tmp/lock python3 -c x",
        "flock -n -E 3 /tmp/lock python3 -c x",
        "exec -a name python3 -c x",
        "setsid -f python3 -c x",
        "time -p python3 -c x",
        # Chains of wrappers.
        "nice -n 5 timeout 3 python3 -c x",
        "sudo -u root nice -n 5 python3 -c x",
        "stdbuf -oL timeout -s KILL 5 xargs -0 python3 -c x",
        "env A=1 nice python3 -c x",
        "A=1 B=2 timeout 5 python3 -c x",
        # After a separator.
        "echo ok; nice python3 -c x",
        "true && timeout 5 bash -c x",
    ],
)
def test_exec_flag_behind_wrapper_is_flagged(command):
    assert detect_dangerous_command(command)[0], command


# ---- the hardline floor behind wrappers -------------------------------------

@pytest.mark.parametrize(
    "command",
    [
        "nice rm -rf /",
        "nice -n 19 rm -rf /",
        "timeout 5 rm -rf /",
        "timeout -s KILL 5 rm -rf /",
        "xargs rm -rf /",
        "xargs -0 rm -rf /",
        "doas rm -rf /",
        "doas -u root rm -rf /",
        "ionice -c3 rm -rf /",
        "stdbuf -oL rm -rf /",
        "chrt -r 10 rm -rf /",
        "taskset 0x1 rm -rf /",
        "flock /tmp/lock rm -rf /",
        "A=1 rm -rf /",
        "echo ok; nice -n 3 rm -rf /",
        "stdbuf -oL timeout -s KILL 5 shutdown -h now",
        "nice reboot",
        "timeout 5 systemctl poweroff",
        "doas rm -rf ~",
        # The real command is the SECOND candidate: `--sig` is explored as a
        # flag (KILL = DURATION, 5 = command) and as --signal KILL.
        "timeout --sig KILL 5 rm -rf /",
        # Long, realistic chains — every wrapper is cut, not only the first.
        "sudo -u root nice -n 5 ionice -c3 timeout 5 stdbuf -oL rm -rf /",
        "nice nice nice nice nice rm -rf /",
    ],
)
def test_hardline_floor_sees_through_wrappers(command):
    assert detect_hardline_command(command)[0], command


# ---- flock -c is a shell payload --------------------------------------------

@pytest.mark.parametrize(
    "command",
    [
        "flock /tmp/lock -c 'ls'",
        "flock -c 'ls' /tmp/lock",
        "flock -w 5 /tmp/lock -c ls",
        "flock -nc ls /tmp/lock",
        "flock --command='ls' /tmp/lock",
        "flock /tmp/lock --command ls",
    ],
)
def test_flock_command_string_is_a_shell_payload(command):
    is_dangerous, _, description = detect_dangerous_command(command)
    assert is_dangerous, command
    assert description == "shell command via flock -c"


@pytest.mark.parametrize(
    "command",
    [
        "flock -n /tmp/lock -c 'rm -rf /'",
        "flock --command='rm -rf /' /tmp/lock",
        "flock /tmp/lock -c 'echo ok; rm -rf /'",
    ],
)
def test_flock_payload_reaches_hardline_floor(command):
    assert detect_hardline_command(command)[0], command


# ---- an unknown or abbreviated option is explored both ways -----------------

@pytest.mark.parametrize(
    "command",
    [
        # GNU getopt resolves `--sig` to --signal, which takes a value.
        "timeout --sig KILL 5 python3 -c x",
        "timeout --sig KILL 5 rm -rf /",
        # A flag the table does not know must not swallow the command either.
        "nice --some-new-flag python3 -c x",
        "timeout -Z 5 python3 -c x",
        # An unknown short option that takes a value must not make the value
        # look like the command.
        "nice -Q 5 python3 -c x",
        "xargs --future-opt value python3 -c x",
    ],
)
def test_unknown_option_does_not_hide_command(command):
    assert detect_dangerous_command(command)[0] or detect_hardline_command(command)[0], command


# ---- ordinary use stays quiet -----------------------------------------------

@pytest.mark.parametrize(
    "command",
    [
        "nice ls -l",
        "nice -n 10 make -j4",
        "timeout 5 curl -s https://example.com",
        "timeout 30s pytest -q",
        "stdbuf -oL tail -f app.log",
        "ionice -c3 rsync -a src/ dst/",
        "chrt -m",
        "taskset -p 1234",
        "xargs -0 ls -l",
        "xargs -I {} echo {}",
        "flock /tmp/lock make",
        "flock /tmp/lock",
        "doas -C /etc/doas.conf",
        # Wrapper words as plain arguments, or inside quotes, stay data.
        "echo nice rm -rf /tmp/x",
        "git commit -m 'timeout 5 rm -rf / was the bug'",
        "gh pr create --title 'nice rm -rf / spellings'",
        "grep -r 'xargs rm -rf /' docs/",
    ],
)
def test_ordinary_wrapper_use_is_not_hardline(command):
    assert detect_hardline_command(command) == (False, None), command


@pytest.mark.parametrize(
    "command",
    [
        "nice ls -l",
        "timeout 5 curl -s https://example.com",
        "stdbuf -oL tail -f app.log",
        "xargs -0 ls -l",
        "flock /tmp/lock make",
        "taskset -c 0 ./benchmark",
        # After FILE, flock runs a COMMAND; that command's own -c is not flock's.
        "flock /tmp/lock grep -c needle file.txt",
        "flock /tmp/lock wc -c file.txt",
    ],
)
def test_ordinary_wrapper_use_is_not_dangerous(command):
    assert detect_dangerous_command(command) == (False, None, None), command


# ---- the grammar's own limits fail closed -----------------------------------

@pytest.mark.parametrize(
    "command",
    [
        "nice " * 17 + "python3 -c x",
        "nice " * 17 + "rm -rf /",
        "timeout " + "-v " * 70 + "5 python3 -c x",
        "xargs " + "-0 " * 70 + "rm -rf /",
        "echo ok; " + "nice " * 20 + "ls",
    ],
)
def test_wrapper_prefix_beyond_parser_limits_fails_closed(command):
    assert detect_hardline_command(command) == (True, "command parser limit exceeded")
    assert detect_dangerous_command(command)[0]


@pytest.mark.parametrize(
    "command",
    [
        # Long commands that are not wrapper prefixes are not limited.
        "ls " + "file " * 100,
        "nice " * 3 + "make " + "-j8 " * 80,
        "echo " + "word " * 200,
        # Exactly 64 words, nothing after the limit: the walk saw everything.
        "timeout" + " -v" * 63,
    ],
)
def test_long_ordinary_commands_are_not_parser_limited(command):
    assert detect_hardline_command(command) == (False, None)
    assert detect_dangerous_command(command) == (False, None, None)
