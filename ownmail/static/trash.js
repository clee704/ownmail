// Restore or delete messages in trash.
(function() {
    function restoreSelected() {
        var ids = selectedIds().join(',');
        if (!ids) return;
        ownmailMessageAction({
            url: '/restore-bulk',
            request: {method: 'POST', headers: {'Content-Type': 'application/x-www-form-urlencoded'}, body: 'ids=' + encodeURIComponent(ids)},
            pending: 'Restoring messages…',
            success: 'Messages restored from trash.',
            failure: 'Could not restore every selected message.',
            navigate: function() { location.href = location.href; }
        });
    }
    function deleteForeverSelected() {
        var ids = selectedIds();
        if (!ids.length || !confirm('Permanently delete ' + ids.length + ' email(s)? This cannot be undone.')) return;
        ownmailMessageAction({
            url: '/delete-forever',
            request: {method: 'POST', headers: {'Content-Type': 'application/x-www-form-urlencoded'}, body: 'ids=' + encodeURIComponent(ids.join(','))},
            pending: 'Deleting messages forever…',
            success: 'Messages deleted forever.',
            failure: 'Could not delete every selected message forever.',
            navigate: function() { location.href = location.href; }
        });
    }
    function emptyTrash(event) {
        event.preventDefault();
        if (!confirm('Permanently delete all ' + this.dataset.count + ' email(s) in trash? This cannot be undone.')) return;
        ownmailMessageAction({
            url: '/empty-trash',
            request: {method: 'POST'},
            pending: 'Emptying trash…',
            success: 'Trash emptied.',
            failure: 'Could not delete every message in trash.',
            navigate: function() { location.href = '/trash'; }
        });
    }

    document.querySelector('[data-list-action="restore"]').addEventListener('click', restoreSelected);
    document.querySelector('[data-list-action="delete-forever"]').addEventListener('click', deleteForeverSelected);
    document.getElementById('ownmail-empty-trash').addEventListener('submit', emptyTrash);
})();
