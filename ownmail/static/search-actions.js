// Move selected messages or a whole conversation to trash.
(function() {
    function trashSelected() {
        var ids = selectedIds();
        if (ids.length) trashMessages(ids, 'Move ' + ids.length + ' email(s) to trash?');
    }
    function trashConversation(button) {
        var ids = button.dataset.ids.split(',');
        var onServer = Number(button.dataset.onServer);
        trashMessages(ids, 'Move the whole conversation (' + ids.length + ' email(s)) to trash?' +
            (onServer ? ' ' + onServer + ' Active email(s) on the mail server stay there.' : ''));
    }
    function trashMessages(ids, question) {
        if (!confirm(question)) return;
        ownmailMessageAction({
            url: '/trash-bulk',
            request: {method: 'POST', headers: {'Content-Type': 'application/x-www-form-urlencoded'}, body: 'ids=' + encodeURIComponent(ids.join(','))},
            pending: 'Moving messages to trash…',
            success: 'Messages moved to trash.',
            failure: 'Could not move every selected message to trash.',
            navigate: function() { location.href = location.href; }
        });
    }

    document.querySelector('[data-list-action="trash"]').addEventListener('click', trashSelected);
    // The button arrives with the messages of its conversation.
    document.getElementById('ownmail-email-list').addEventListener('click', function(event) {
        var button = event.target.closest('[data-list-action="trash-conversation"]');
        if (button) trashConversation(button);
    });
})();
