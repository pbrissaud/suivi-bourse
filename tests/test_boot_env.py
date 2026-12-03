"""The boot variables (#740).

Every test here reads a **dict**. That is the point of the module being pure:
"nothing is set" and "a blank value" are ordinary arguments rather than
monkeypatched globals, and the process environment the suite happens to run in
cannot make one of them pass by accident.
"""
from pathlib import Path

import pytest

from application import boot_env


# --------------------------------------------------------------------- #
# The three boot values
# --------------------------------------------------------------------- #

def test_nothing_set_gives_the_three_container_defaults():
    """**The defaults describe the container**, and it is the Docker-less
    deployment that overrides them — the reverse of v4, where compose always
    rendered every variable and made the app's own defaults dead code."""
    boot = boot_env.read({})

    assert boot.store_dir == Path('/data')
    assert boot.web_port == 8080
    assert boot.log_level == 'INFO'


def test_the_one_path_is_a_directory_and_never_a_file():
    """The app names its own store file and its write-ahead log inside the one
    it is given. That is what removes the whole class of mistake where the path
    exists but its parent is not mounted — and it is what makes the mount
    observation decidable, since a *directory* can be interrogated before the
    file it will hold exists."""
    boot = boot_env.read({'SB_STORE_DIR': '/var/lib/suivi-bourse'})

    assert boot.store_dir == Path('/var/lib/suivi-bourse')
    # The store file is named by the app, beneath the directory it was given.
    from application import store

    assert boot.store_dir / store.STORE_FILENAME == \
        Path('/var/lib/suivi-bourse/suivi-bourse.duckdb')


@pytest.mark.parametrize('name', [
    'SB_STORE_DIR', 'SB_WEB_PORT', 'LOG_LEVEL',
])
def test_a_blank_value_counts_as_unset_for_every_one_of_the_three(name):
    """Compose renders an undefined substitution as the **empty string** rather
    than omitting the variable, so ``SB_FOO=${FOO}`` with no ``FOO`` hands the
    container ``SB_FOO=""``. Read literally, every ``int()`` downstream blows up
    at boot and every path becomes the current directory."""
    assert boot_env.read({name: '   '}) == boot_env.read({})


@pytest.mark.parametrize('raw', ['debug', 'Debug', 'DEBUG', ' debug '])
def test_the_log_level_is_read_in_any_case(raw):
    """#1487: ``LOG_LEVEL=debug`` in a compose file is a reasonable thing to write."""
    assert boot_env.read({'LOG_LEVEL': raw}).log_level == 'DEBUG'


@pytest.mark.parametrize('raw', ['TRACE', 'chatty', 'NOTSET'])
def test_an_unknown_log_level_falls_back_to_info(raw):
    """Never a failed boot: the app and uvicorn both log at INFO, and the boot says so."""
    assert boot_env.read({'LOG_LEVEL': raw}).log_level == 'INFO'


def test_there_is_no_reader_of_booleans_left():
    """The one name that was a flag was the metrics one, and it left with the
    exporter. A reader kept for the boolean variable that may never
    come is a rule nothing exercises — the same reason the redaction rule left
    with ``INFLUXDB_TOKEN`` rather than waiting for a second secret."""
    assert not hasattr(boot_env, 'flag')
    assert 'flag' not in boot_env.__all__


def test_a_value_that_is_not_an_integer_names_the_variable_it_came_from():
    with pytest.raises(ValueError, match='SB_WEB_PORT'):
        boot_env.read({'SB_WEB_PORT': 'eight thousand'})


def test_there_is_no_variable_that_turns_the_page_off():
    """Headless is a **usage, not a setting**: the page has no port of its own —
    it is served on the API's socket — so a switch for it would be a dial *of
    the store*, in a product that has just deleted its only restart-scoped
    dial. What an operator stops serving is the page; never the API, which is
    the only non-interactive path to answering the currency.
    """
    for name in boot_env.READ:
        assert 'WEB_ENABLED' not in name
        assert 'UI_' not in name

    # And setting the name someone will try does nothing at all.
    assert boot_env.read({'SB_WEB_ENABLED': 'false'}).web_port == 8080


# --------------------------------------------------------------------- #
# The inventory
# --------------------------------------------------------------------- #

def test_the_read_set_is_exactly_the_inventory():
    """Every name the boot reads is in the inventory, and nothing else is."""
    assert boot_env.READ == {name for name, _ in boot_env.INVENTORY}
    assert len(boot_env.INVENTORY) == 6


# --------------------------------------------------------------------- #
# SB_DOCUMENTATION_URL (#1446)
# --------------------------------------------------------------------- #

DEFAULT_DOCS = 'https://pbrissaud.github.io/suivi-bourse'


@pytest.mark.parametrize('value', [None, '', '   '])
def test_the_documentation_root_defaults_when_unset_or_blank(value):
    env = {} if value is None else {'SB_DOCUMENTATION_URL': value}
    assert boot_env.read(env).documentation_url == DEFAULT_DOCS


@pytest.mark.parametrize('value, root', [
    ('https://docs.example.net/suivi-bourse/', 'https://docs.example.net/suivi-bourse'),
    (' https://docs.example.net/suivi-bourse ', 'https://docs.example.net/suivi-bourse'),
    ('https://docs-staging.example.net', 'https://docs-staging.example.net'),
    ('https://docs-staging.example.net//', 'https://docs-staging.example.net'),
    ('http://nas.lan:8000/docs', 'http://nas.lan:8000/docs'),
])
def test_the_documentation_root_is_kept_without_its_trailing_slash(value, root):
    assert boot_env.read({'SB_DOCUMENTATION_URL': value}).documentation_url == root


@pytest.mark.parametrize('value', [
    'docs.example', '/suivi-bourse', 'ftp://docs.example', 'https://', '//docs.example', 'http://[::1',
    'https://' + 'user:pw' + '@docs.lan/x', 'https://docs.lan/x?a=1', 'https://docs.lan/x?', 'https://docs.lan/x#f',
    'https://docs.lan/#', 'http://docs.lan:99999', 'http://docs.lan:abc', 'http://ho st/x',
    'https://docs.lan/a b', 'https://docs.lan\\@evil.example'])
def test_a_documentation_root_that_is_not_an_absolute_http_url_names_the_variable(value):
    with pytest.raises(ValueError, match='SB_DOCUMENTATION_URL'):
        boot_env.read({'SB_DOCUMENTATION_URL': value})


def test_a_rejected_documentation_root_never_logs_its_credentials():
    with pytest.raises(ValueError) as caught:
        boot_env.read({'SB_DOCUMENTATION_URL': 'ftp://' + 'user:secret' + '@docs.lan'})
    assert 'secret' not in str(caught.value)
