"""Tests for canonical system-label role resolution."""

import pytest

from ownmail import roles


class TestGmailLabels:
    """Gmail API system label IDs are stable and unlocalized."""

    @pytest.mark.parametrize(
        "label_id,expected",
        [
            ("INBOX", roles.INBOX),
            ("SENT", roles.SENT),
            ("DRAFT", roles.DRAFTS),  # Gmail spells it singular
            ("TRASH", roles.TRASH),
            ("SPAM", roles.SPAM),
        ],
    )
    def test_system_labels_resolve(self, label_id, expected):
        assert roles.role_for_gmail_label(label_id) == expected

    @pytest.mark.parametrize("label_id", ["CATEGORY_PROMOTIONS", "STARRED", "IMPORTANT", "Receipts", ""])
    def test_other_labels_have_no_role(self, label_id):
        assert roles.role_for_gmail_label(label_id) is None

    def test_lookup_is_case_sensitive(self):
        """Gmail IDs are uppercase; a user label 'Trash' must not match."""
        assert roles.role_for_gmail_label("Trash") is None


class TestImapSpecialUse:
    """RFC 6154 attributes are the authoritative signal."""

    @pytest.mark.parametrize(
        "flag,expected",
        [
            ("\\All", roles.ALL),
            ("\\Drafts", roles.DRAFTS),
            ("\\Junk", roles.SPAM),
            ("\\Sent", roles.SENT),
            ("\\Trash", roles.TRASH),
        ],
    )
    def test_attributes_resolve(self, flag, expected):
        assert roles.role_for_imap_folder("Whatever", f"\\HasNoChildren {flag}") == expected

    def test_case_insensitive(self):
        assert roles.role_for_imap_folder("x", "\\TRASH") == roles.TRASH

    def test_archive_is_a_filing_place_not_a_role(self):
        """TASK-114: Archive folders are listed with the labels."""
        assert roles.role_for_imap_folder("Archive", "\\Archive") is None
        assert roles.role_for_label("Archive", gmail=False) is None

    def test_beats_a_conflicting_name(self):
        """The server's own answer wins over the fallback table."""
        assert roles.role_for_imap_folder("Archive", "\\Trash") == roles.TRASH

    def test_resolves_names_no_table_could_cover(self):
        """The point of SPECIAL-USE: works for names we've never seen."""
        assert roles.role_for_imap_folder("Prullenbak", "\\Trash") == roles.TRASH
        assert roles.role_for_imap_folder("[Gmail]/전우편지", "\\All") == roles.ALL

    def test_unrelated_flags_ignored(self):
        assert roles.role_for_imap_folder("Receipts", "\\HasChildren \\Marked") is None


class TestImapInbox:
    def test_inbox_is_case_insensitive(self):
        """RFC 3501 mandates INBOX and mandates it be case-insensitive."""
        for name in ("INBOX", "inbox", "Inbox", "InBoX"):
            assert roles.role_for_imap_folder(name) == roles.INBOX

    def test_subfolder_of_inbox_is_not_inbox(self):
        assert roles.role_for_imap_folder("INBOX.Receipts", delimiter=".") is None


class TestImapNameFallback:
    """For servers too old to advertise SPECIAL-USE."""

    @pytest.mark.parametrize(
        "name,expected",
        [
            ("Trash", roles.TRASH),
            ("Deleted Items", roles.TRASH),
            ("Papierkorb", roles.TRASH),
            ("Junk", roles.SPAM),
            ("Junk E-Mail", roles.SPAM),
            ("Spam", roles.SPAM),
            ("Drafts", roles.DRAFTS),
            ("Sent Items", roles.SENT),
        ],
    )
    def test_common_names(self, name, expected):
        assert roles.role_for_imap_folder(name) == expected

    def test_case_insensitive(self):
        assert roles.role_for_imap_folder("DELETED ITEMS") == roles.TRASH

    @pytest.mark.parametrize(
        "name,expected",
        [
            ("Entw&APw-rfe", roles.DRAFTS),
            ("ENTW&ANw-RFE", roles.DRAFTS),
            ("INBOX/&j,dg0TDhMPww6w-", roles.SPAM),
            ("&x4TC3Lz0rQDVaA-", roles.DRAFTS),
            ("&vPStANVo-", None),
            ("R&-D", None),
        ],
    )
    def test_names_are_decoded_from_the_form_that_servers_send(self, name, expected):
        assert roles.role_for_imap_folder(name) == expected
        assert roles.role_for_label(name, gmail=False) == expected

    @pytest.mark.parametrize("name", ["Entw&APw", "Entw&AP-rfe", "Entw&A-rfe", "Entw&!!!-rfe", "Entw&2AA-rfe", "&ü-"])
    def test_invalid_encoding_has_no_role(self, name):
        assert roles.role_for_imap_folder(name) is None

    @pytest.mark.parametrize(
        "name,delimiter",
        [
            ("[Gmail]/Trash", "/"),
            ("INBOX.Trash", "."),
            ("Mail/Archive/Trash", "/"),
        ],
    )
    def test_matches_leaf_not_whole_path(self, name, delimiter):
        assert roles.role_for_imap_folder(name, delimiter=delimiter) == roles.TRASH

    def test_wrong_delimiter_does_not_split(self):
        assert roles.role_for_imap_folder("INBOX.Trash", delimiter="/") is None

    def test_empty_delimiter_uses_whole_name(self):
        """Some servers report a flat namespace with no delimiter."""
        assert roles.role_for_imap_folder("Trash", delimiter="") == roles.TRASH

    def test_user_folder_has_no_role(self):
        assert roles.role_for_imap_folder("Receipts") is None


class TestStoredLabels:
    """Resolving labels already written to the archive."""

    def test_resolves_gmail_and_imap_vocabularies(self):
        assert roles.role_for_label("TRASH", gmail=False) == roles.TRASH
        assert roles.role_for_label("[Gmail]/Spam", gmail=False) == roles.SPAM

    def test_tries_both_delimiters(self):
        """The archive doesn't record which delimiter the server used."""
        assert roles.role_for_label("INBOX.Trash", gmail=False) == roles.TRASH
        assert roles.role_for_label("[Gmail]/Trash", gmail=False) == roles.TRASH

    def test_plain_name(self):
        assert roles.role_for_label("Deleted Items", gmail=False) == roles.TRASH

    def test_user_label_has_no_role(self):
        assert roles.role_for_label("Receipts", gmail=False) is None

    def test_resolves_gmails_catch_all_folder(self):
        """Its SPECIAL-USE flag is gone once the name is stored as a label."""
        assert roles.role_for_label("[Gmail]/All Mail", gmail=False) == roles.ALL
        assert roles.role_for_label("Alle Nachrichten", gmail=False) == roles.ALL

    def test_single_word_all_spellings_are_not_matched(self):
        """'Todos' is a plausible user label, so the table only holds phrases."""
        assert roles.role_for_label("Todos", gmail=False) is None
        assert roles.role_for_label("All", gmail=False) is None


class TestGmailStoredLabels:
    """Gmail names its system labels exactly, so only those resolve (TASK-26)."""

    def test_system_label_ids_and_imap_namespace_resolve(self):
        assert roles.role_for_label("TRASH", gmail=True) == roles.TRASH
        assert roles.role_for_label("INBOX", gmail=True) == roles.INBOX
        assert roles.role_for_label("[Gmail]/Sent Mail", gmail=True) == roles.SENT
        assert roles.role_for_label("[Google Mail]/Bin", gmail=True) == roles.TRASH
        assert roles.role_for_label("[Gmail]/All Mail", gmail=True) == roles.ALL

    def test_user_labels_named_like_system_folders_have_no_role(self):
        for label in ("Trash", "Bin", "Junk", "Drafts", "Sent Items", "Work/Junk"):
            assert roles.role_for_label(label, gmail=True) is None, label

    def test_generic_imap_keeps_the_name_table(self):
        assert roles.role_for_label("Junk", gmail=False) == roles.SPAM


class TestStaleStateLabels:
    """Labels that recorded where a message was, and were never refreshed."""

    def test_holds_the_two_capture_time_states(self):
        assert roles.STALE_STATE_LABELS == frozenset({"INBOX", "DRAFT"})

    def test_excludes_trash_and_spam(self):
        """reconcile sweeps the archive for exactly those, so it needs them."""
        assert not roles.STALE_STATE_LABELS & {"TRASH", "SPAM"}

    def test_every_member_resolves_to_a_role(self):
        """A typo here would silently hide nothing at all."""
        assert all(roles.role_for_label(label, gmail=True) for label in roles.STALE_STATE_LABELS)


class TestRoleSet:
    def test_default_exclusions_are_real_roles(self):
        assert roles.DEFAULT_EXCLUDE_ROLES <= roles.ROLES

    def test_every_resolvable_role_is_in_the_set(self):
        resolved = {
            roles.role_for_imap_folder("INBOX"),
            roles.role_for_imap_folder("x", "\\All"),
            roles.role_for_imap_folder("x", "\\Drafts"),
            roles.role_for_imap_folder("x", "\\Junk"),
            roles.role_for_imap_folder("x", "\\Sent"),
            roles.role_for_imap_folder("x", "\\Trash"),
        }
        assert resolved == set(roles.ROLES)


class TestResolveExcludeRoles:
    """What a source's exclude_roles setting actually resolves to."""

    def test_absent_takes_the_default(self):
        assert roles.resolve_exclude_roles(None) == frozenset({"inbox", "drafts", "trash", "spam"})

    def test_empty_list_is_honoured_and_still_fixes_trash_and_spam(self):
        """Unlike exclude_folders, [] is a statement rather than an unset key."""
        assert roles.resolve_exclude_roles([]) == frozenset({"trash", "spam"})

    def test_a_choice_is_unioned_with_the_fixed_roles(self):
        assert roles.resolve_exclude_roles(["inbox"]) == frozenset({"inbox", "trash", "spam"})

    def test_sent_is_not_in_the_default(self):
        """Outgoing mail has no triage step, so waiting for one archives nothing."""
        assert roles.SENT not in roles.DEFAULT_EXCLUDE_ROLES
        assert roles.SENT not in roles.CONFIGURABLE_EXCLUDE_ROLES

    def test_every_configurable_role_is_transient(self):
        """A configurable exclusion has to have its departures detected."""
        assert roles.CONFIGURABLE_EXCLUDE_ROLES <= roles.TRANSIENT_EXCLUDE_ROLES
