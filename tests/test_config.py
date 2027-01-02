"""Tests for configuration loading and validation."""

from pathlib import Path

import pytest

from ownmail.config import (
    get_archive_root,
    get_source_by_account,
    get_source_by_name,
    get_sources,
    load_config,
    mcp_redirect_hosts,
    parse_secret_ref,
    validate_config,
)


class TestLoadConfig:
    """Tests for load_config function."""

    def test_load_empty_when_no_file(self, temp_dir):
        """Test that empty dict is returned when no config exists."""
        config = load_config(config_path=temp_dir / "nonexistent.yaml")
        assert config == {}

    def test_load_config_from_explicit_path(self, temp_dir):
        """Test loading config from explicit path."""
        config_path = temp_dir / "config.yaml"
        config_path.write_text("""
archive_root: /test/path
sources:
  - name: test_source
    type: gmail_api
    account: test@example.com
""")
        config = load_config(config_path=config_path)
        assert config["archive_root"] == "/test/path"
        assert len(config["sources"]) == 1

    def test_load_config_from_cwd(self, temp_dir, monkeypatch):
        """Test loading config from current working directory."""
        config_path = temp_dir / "config.yaml"
        config_path.write_text("archive_root: /from/cwd\n")
        monkeypatch.chdir(temp_dir)
        config = load_config()
        assert config["archive_root"] == "/from/cwd"

    def test_load_config_from_script_dir_fallback(self, temp_dir, monkeypatch):
        """Test loading config from script directory as fallback."""
        # Change to temp_dir so there's no cwd config.yaml
        fallback_dir = temp_dir / "fallback"
        fallback_dir.mkdir()
        config_path = fallback_dir / "config.yaml"
        config_path.write_text("archive_root: /from/script_dir\n")
        # Change to a directory without config.yaml
        monkeypatch.chdir(temp_dir)
        config = load_config(script_dir=fallback_dir)
        assert config.get("archive_root") == "/from/script_dir"


class TestGetArchiveRoot:
    """Tests for get_archive_root function."""

    def test_returns_archive_root_from_config(self):
        """Test getting archive_root from config."""
        config = {"archive_root": "/custom/path"}
        result = get_archive_root(config)
        assert result == Path("/custom/path")

    def test_returns_archive_dir_legacy(self):
        """Test getting archive_dir (legacy key) from config."""
        config = {"archive_dir": "/legacy/path"}
        result = get_archive_root(config)
        assert result == Path("/legacy/path")

    def test_archive_root_takes_precedence(self):
        """Test that archive_root takes precedence over archive_dir."""
        config = {"archive_root": "/new/path", "archive_dir": "/old/path"}
        result = get_archive_root(config)
        assert result == Path("/new/path")

    def test_returns_default_when_not_in_config(self):
        """Test returning default when not specified."""
        config = {}
        result = get_archive_root(config, default=Path("/default"))
        assert result == Path("/default")

    def test_returns_cwd_archive_when_no_default(self):
        """Test returning cwd/archive when no config and no default."""
        config = {}
        result = get_archive_root(config)
        assert result == Path.cwd() / "archive"


class TestGetSources:
    """Tests for get_sources function."""

    def test_returns_empty_list_when_no_sources(self):
        """Test returning empty list when no sources configured."""
        config = {}
        assert get_sources(config) == []

    def test_returns_sources_list(self):
        """Test returning sources list from config."""
        config = {
            "sources": [
                {"name": "source1", "type": "gmail_api"},
                {"name": "source2", "type": "imap"},
            ]
        }
        sources = get_sources(config)
        assert len(sources) == 2
        assert sources[0]["name"] == "source1"
        assert sources[1]["name"] == "source2"


class TestGetSourceByName:
    """Tests for get_source_by_name function."""

    def test_finds_source_by_name(self):
        """Test finding a source by its name."""
        config = {
            "sources": [
                {"name": "gmail_personal", "account": "personal@gmail.com"},
                {"name": "gmail_work", "account": "work@company.com"},
            ]
        }
        source = get_source_by_name(config, "gmail_work")
        assert source is not None
        assert source["account"] == "work@company.com"

    def test_finds_a_number_by_its_text(self):
        """YAML reads an unquoted name like 2024 as a number, and --source passes text."""
        source = {"name": 2024}
        assert get_source_by_name({"sources": [source]}, "2024") is source

    def test_returns_none_when_not_found(self):
        """Test returning None when source name not found."""
        config = {"sources": [{"name": "existing"}]}
        assert get_source_by_name(config, "nonexistent") is None

    def test_returns_none_when_no_sources(self):
        """Test returning None when no sources configured."""
        config = {}
        assert get_source_by_name(config, "any") is None


class TestGetSourceByAccount:
    """Tests for get_source_by_account function."""

    def test_finds_source_by_account(self):
        """Test finding a source by its account email."""
        config = {
            "sources": [
                {"name": "source1", "account": "alice@example.com"},
                {"name": "source2", "account": "bob@example.com"},
            ]
        }
        source = get_source_by_account(config, "bob@example.com")
        assert source is not None
        assert source["name"] == "source2"

    def test_returns_none_when_not_found(self):
        """Test returning None when account not found."""
        config = {"sources": [{"account": "exists@test.com"}]}
        assert get_source_by_account(config, "notfound@test.com") is None


class TestParseSecretRef:
    """Tests for parse_secret_ref function."""

    def test_parses_keychain_ref(self):
        """Test parsing keychain secret reference."""
        result = parse_secret_ref("keychain:oauth-token/alice@gmail.com")
        assert result == {"type": "keychain", "key": "oauth-token/alice@gmail.com"}

    def test_raises_on_invalid_format(self):
        """Test that invalid format raises ValueError without echoing a pasted secret."""
        with pytest.raises(ValueError, match="Invalid secret_ref format") as error:
            parse_secret_ref("pasted-token-value")
        assert "pasted-token-value" not in str(error.value)

    def test_raises_on_unsupported_type(self):
        """Test that unsupported type raises ValueError without echoing the value."""
        with pytest.raises(ValueError, match="Unsupported secret_ref type") as error:
            parse_secret_ref("user:password")
        assert "user" not in str(error.value) and "password" not in str(error.value)


class TestValidateConfig:
    """Tests for validate_config function."""

    def test_valid_config_returns_no_errors(self):
        """Test that a valid config returns no errors."""
        config = {
            "archive_root": "/test",
            "sources": [
                {
                    "name": "gmail_personal",
                    "type": "gmail_api",
                    "account": "test@gmail.com",
                    "auth": {"secret_ref": "keychain:oauth-token/test@gmail.com"},
                }
            ],
        }
        errors = validate_config(config)
        assert errors == []

    def test_missing_name_field(self):
        """Test error when source missing name."""
        config = {"sources": [{"type": "gmail_api"}]}
        errors = validate_config(config)
        assert any("missing 'name'" in e for e in errors)

    def test_duplicate_source_names(self):
        """Test error on duplicate source names."""
        config = {
            "sources": [
                {
                    "name": "same_name",
                    "type": "gmail_api",
                    "account": "a@test.com",
                    "auth": {"secret_ref": "keychain:a"},
                },
                {
                    "name": "same_name",
                    "type": "gmail_api",
                    "account": "b@test.com",
                    "auth": {"secret_ref": "keychain:b"},
                },
            ]
        }
        errors = validate_config(config)
        assert any("Duplicate source name" in e for e in errors)

    def test_missing_type_field(self):
        """Test error when source missing type."""
        config = {"sources": [{"name": "test", "account": "test@test.com", "auth": {"secret_ref": "keychain:test"}}]}
        errors = validate_config(config)
        assert any("missing 'type'" in e for e in errors)

    def test_unknown_source_type(self):
        """Test error on unknown source type."""
        config = {
            "sources": [
                {"name": "test", "type": "unknown", "account": "test@test.com", "auth": {"secret_ref": "keychain:test"}}
            ]
        }
        errors = validate_config(config)
        assert any("unknown type" in e for e in errors)

    def test_missing_account_field(self):
        """Test error when source missing account."""
        config = {"sources": [{"name": "test", "type": "gmail_api", "auth": {"secret_ref": "keychain:test"}}]}
        errors = validate_config(config)
        assert any("missing 'account'" in e for e in errors)

    def test_missing_auth_secret_ref(self):
        """Test error when source missing auth.secret_ref."""
        config = {"sources": [{"name": "test", "type": "gmail_api", "account": "test@test.com"}]}
        errors = validate_config(config)
        assert any("missing 'auth.secret_ref'" in e for e in errors)

    def test_invalid_secret_ref_format(self):
        """Test error on invalid secret_ref format."""
        config = {
            "sources": [
                {
                    "name": "test",
                    "type": "gmail_api",
                    "account": "test@test.com",
                    "auth": {"secret_ref": "invalid-no-colon"},
                }
            ]
        }
        errors = validate_config(config)
        assert any("Invalid secret_ref" in e for e in errors)

    def test_imap_requires_host(self):
        """Test error when IMAP source missing host."""
        config = {
            "sources": [
                {"name": "test", "type": "imap", "account": "test@test.com", "auth": {"secret_ref": "keychain:test"}}
            ]
        }
        errors = validate_config(config)
        assert any("IMAP requires 'host'" in e for e in errors)

    def test_valid_imap_config(self):
        """Test that valid IMAP config returns no errors."""
        config = {
            "sources": [
                {
                    "name": "work_imap",
                    "type": "imap",
                    "account": "test@company.com",
                    "host": "imap.company.com",
                    "auth": {"secret_ref": "keychain:imap-password/test@company.com"},
                }
            ]
        }
        errors = validate_config(config)
        assert errors == []

    @pytest.mark.parametrize(
        "source_type,value,problem",
        [
            ("imap", True, None),
            ("imap", False, None),
            ("imap", "yes", "must be true or false"),
            ("imap", 1, "must be true or false"),
            ("gmail_api", True, "only supported for imap"),
        ],
    )
    def test_allow_cleanup_is_an_imap_switch(self, source_type, value, problem):
        source = {
            "name": "mail",
            "type": source_type,
            "account": "test@example.com",
            "host": "imap.example.com",
            "auth": {"secret_ref": "keychain:test"},
            "allow_cleanup": value,
        }
        errors = validate_config({"sources": [source]})
        assert len(errors) == (1 if problem else 0)
        assert not problem or problem in errors[0]

    def test_empty_sources_is_valid(self):
        """Test that empty sources is valid (no errors)."""
        config = {"sources": []}
        errors = validate_config(config)
        assert errors == []


class TestMcpRedirectHosts:
    """Tests for the list of hosts to which MCP clients may redirect."""

    @pytest.mark.parametrize("config", [{}, {"mcp": None}, {"mcp": {}}])
    def test_absent_setting_allows_any_host(self, config):
        assert mcp_redirect_hosts(config) is None
        assert validate_config(config) == []

    @pytest.mark.parametrize(
        "value", [None, [], "claude.ai", ["https://claude.ai"], ["*.claude.ai"], ["claude.ai/callback"], [443], [None]]
    )
    def test_mistake_is_an_error(self, value):
        errors = validate_config({"mcp": {"redirect_hosts": value}})
        assert len(errors) == 1 and "mcp.redirect_hosts" in errors[0]

    def test_group_must_be_a_mapping(self):
        assert validate_config({"mcp": ["claude.ai"]}) == ["mcp must be a group of settings"]


class TestGetDbDir:
    """Tests for get_db_dir."""

    def test_returns_none_when_unset(self):
        """With no db_dir configured, the archive root should be used."""
        from ownmail.config import get_db_dir

        assert get_db_dir({}) is None

    def test_returns_configured_path(self):
        """A configured db_dir should come back as a Path."""
        from pathlib import Path

        from ownmail.config import get_db_dir

        assert get_db_dir({"db_dir": "/var/lib/ownmail"}) == Path("/var/lib/ownmail")

    def test_empty_string_is_treated_as_unset(self):
        """An empty db_dir should fall back to the default."""
        from ownmail.config import get_db_dir

        assert get_db_dir({"db_dir": ""}) is None


class TestExcludeRolesValidation:
    """The download filter's config surface rejects what it cannot honour."""

    def _config(self, exclude_roles):
        source = {
            "name": "personal",
            "type": "gmail_api",
            "account": "alice@gmail.com",
            "auth": {"secret_ref": "keychain:oauth-token/alice@gmail.com"},
        }
        if exclude_roles is not None:
            source["exclude_roles"] = exclude_roles
        return {"sources": [source]}

    def test_the_configurable_roles_are_accepted(self):
        from ownmail.config import validate_config

        assert validate_config(self._config(["inbox", "drafts"])) == []

    def test_an_absent_key_is_fine(self):
        from ownmail.config import validate_config

        assert validate_config(self._config(None)) == []

    def test_an_empty_list_is_a_valid_choice(self):
        from ownmail.config import validate_config

        assert validate_config(self._config([])) == []

    @pytest.mark.parametrize("role", ["trash", "spam"])
    def test_a_fixed_role_is_rejected_as_already_excluded(self, role):
        """Accepting it silently would teach that removing it re-admits trash."""
        from ownmail.config import validate_config

        errors = validate_config(self._config([role]))
        assert len(errors) == 1
        assert "always excluded" in errors[0]
        assert role in errors[0]

    @pytest.mark.parametrize("role", ["sent", "archive", "all", "Inbox", "newsletters"])
    def test_anything_else_is_rejected_as_not_a_filter_term(self, role):
        from ownmail.config import validate_config

        errors = validate_config(self._config([role]))
        assert len(errors) == 1
        assert "not an excludable role" in errors[0]

    def test_a_bare_string_is_rejected_rather_than_iterated(self):
        """'inbox' would otherwise validate as the characters i, n, b, o, x."""
        from ownmail.config import validate_config

        errors = validate_config(self._config("inbox"))
        assert errors == ["Source 'personal': 'exclude_roles' must be a list of role names"]
