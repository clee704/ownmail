"""A configuration file that another user controls is refused."""

import json
import os
import sys
from pathlib import Path

import pytest

from ownmail import cli
from ownmail.file_access import UnsafeConfigError, access_problem
from ownmail.yaml_util import load_yaml

pytestmark = pytest.mark.skipif(os.name == "nt", reason="Windows has no such owners and modes")


@pytest.fixture
def config(tmp_path):
    path = tmp_path / "my config.yaml"
    path.write_text("archive_root: mail\n")
    return path


@pytest.mark.parametrize("mode", [0o600, 0o644, 0o444])
def test_other_users_may_read_the_configuration(config, mode):
    config.chmod(mode)
    assert load_yaml(config) == {"archive_root": "mail"}


@pytest.mark.parametrize("mode", [0o664, 0o646, 0o620])
def test_other_users_may_not_change_the_configuration(config, mode):
    config.chmod(mode)
    with pytest.raises(UnsafeConfigError, match="Other users can change .* run: chmod go-w '.*my config.yaml'"):
        load_yaml(config)


def test_a_configuration_of_another_user_is_refused(config, monkeypatch):
    _report_owner(monkeypatch, os.getuid() + 1, files=True, links=False)
    with pytest.raises(UnsafeConfigError, match=f"belongs to another user.* run: sudo chown -h {os.getuid()} '"):
        load_yaml(config)


def test_wrong_owner_and_mode_are_repaired_together(config, monkeypatch):
    config.chmod(0o644)
    status = config.stat()
    monkeypatch.setattr(os, "getuid", lambda: status.st_uid + 1)
    name = f"'{config}'"
    command = f"run: sudo chown -h {status.st_uid + 1} {name}"
    assert access_problem(config, status, private=True).endswith(f"{command} && chmod 600 {name}")
    assert access_problem(config, config.parent.stat(), private=True).endswith(command)


@pytest.mark.parametrize("linked", [False, True])
def test_a_configuration_of_root_is_used(config, tmp_path, monkeypatch, linked):
    path = _link(tmp_path, config) if linked else config
    _report_owner(monkeypatch, 0, files=True, links=True)
    assert load_yaml(path) == {"archive_root": "mail"}


def test_a_link_to_the_configuration_is_followed(config, tmp_path):
    link = _link(tmp_path, config)
    assert load_yaml(link) == {"archive_root": "mail"}
    config.chmod(0o666)
    with pytest.raises(UnsafeConfigError, match="chmod go-w '.*my config.yaml'"):
        load_yaml(link)


def test_a_link_that_another_user_made_is_refused(config, tmp_path, monkeypatch):
    link = _link(tmp_path, config)
    _report_owner(monkeypatch, os.getuid() + 1, files=False, links=True)
    with pytest.raises(UnsafeConfigError, match="link.yaml belongs to another user"):
        load_yaml(link)


def test_every_link_to_the_configuration_is_checked(config, tmp_path, monkeypatch):
    first = _link(tmp_path, _link(tmp_path, config, "second.yaml").name)
    assert load_yaml(first) == {"archive_root": "mail"}
    _report_owner(monkeypatch, os.getuid() + 1, files=False, links="second.yaml")
    with pytest.raises(UnsafeConfigError, match="second.yaml belongs to another user"):
        load_yaml(first)


def test_a_long_chain_of_links_is_refused(config, tmp_path):
    target = config
    for number in range(10):
        target = _link(tmp_path, target, f"{number}.yaml")
    assert load_yaml(target) == {"archive_root": "mail"}
    with pytest.raises(UnsafeConfigError, match="more than 10 symbolic links"):
        load_yaml(_link(tmp_path, target))


def _link(folder, target, name="link.yaml"):
    link = folder / name
    link.symlink_to(target)
    return link


def _report_owner(monkeypatch, uid, *, files, links):
    def changed(call):
        def status(*args, **kwargs):
            result = list(call(*args, **kwargs))
            if links is True or not isinstance(args[0], Path) or args[0].name == links:
                result[4] = uid
            return os.stat_result(result)

        return status

    if files:
        monkeypatch.setattr(os, "fstat", changed(os.fstat))
    if links:
        monkeypatch.setattr("pathlib.Path.lstat", changed(os.lstat))


@pytest.mark.parametrize("command", [["sources", "list"], ["setup", "--method", "imap"]])
def test_a_command_says_how_to_repair_the_configuration(config, monkeypatch, capsys, command):
    config.chmod(0o666)
    monkeypatch.setattr(sys, "argv", ["ownmail", "--config", str(config), *command])
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    assert stopped.value.code == 1
    assert "chmod go-w" in capsys.readouterr().out


def test_json_output_has_the_reason_without_the_path(config, monkeypatch, capsys):
    config.chmod(0o666)
    monkeypatch.setattr(sys, "argv", ["ownmail", "--config", str(config), "search", "--json", "x"])
    with pytest.raises(SystemExit):
        cli.main()
    output = capsys.readouterr()
    assert "Another user can change the configuration file" in json.dumps(json.loads(output.out))
    assert str(config) not in output.out
    assert "chmod go-w" in output.err
